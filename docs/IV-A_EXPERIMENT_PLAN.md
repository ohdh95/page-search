# IV-A 실험 수행 및 결과 정리 계획

**대상 논문:** CMM-H 기반 그래프 ANNS의 NAND 읽기 비용 특성 분석  
**대상 절:** IV-A. CMM-H에서의 읽기와 연산 간 중첩  
**구현 기준:** [ohdh95/page-search](https://github.com/ohdh95/page-search/tree/2422e169fafca4dd63d6d0fc8297f07f64f54bc3) (`2422e169fafca4dd63d6d0fc8297f07f64f54bc3`)  
**원본 기준:** [Starling Page Search](https://github.com/zilliztech/starling/blob/17dc3e8a011533a62374445f53963e951b72883a/src/page_search.cpp#L213-L350)  
**상태:** 실험 계획. 실제 장치 실험 결과는 아직 없으며, 아래 표의 `TBD`는 측정 후 채울 값이다.

## 1. 실험 목적 및 논문에서 보여줄 내용

SSD 기반 Page Search는 다음 frontier의 페이지에 대한 비동기 I/O를 발행한 뒤 이전에 읽은 페이지의 나머지 노드에 대한 거리 계산 및 이웃 확장을 수행한다. 이후 I/O 완료를 확인하고 현재 frontier의 목표 노드를 처리한다. CMM-H에 이를 일반적인 demand load 기반으로 이식하면 읽기 요청 발행과 완료 대기를 SSD의 비동기 I/O처럼 명시적으로 분리하기 어렵다. 특히 현재 Cylon의 동기식 EPT fault 처리 경로에서는 캐시 미스가 발생한 vCPU의 게스트 실행이 읽기 완료까지 중단된다.

본 절의 목적은 SSD 기반 ANNS의 읽기-연산 파이프라인을 CMM-H에 적용할 때 고려해야 할 실행 방식의 차이를 분석하고, 소프트웨어 주도 선행 읽기를 모사한 헬퍼 스레드를 이용해 읽기 대기를 완화할 수 있는지 확인하는 것이다. 실제 CMM-H의 명시적 prefetch API를 실행하는 것이 아니라, 현재 사용 중인 Cylon 구현에서 사용할 수 없는 해당 기능의 **실행 방식(선행 읽기와 검색 처리의 독립적 진행)** 을 헬퍼의 demand load로 모사한다.

### 연구 질문

| 질문 | 필요한 증거 |
|---|---|
| RQ1. SSD의 기존 Page Search는 읽기-연산 파이프라인을 활용하는가? | SSD async/sync 실행 순서, 지연 및 대기 시간 비교; 가능하면 실제 I/O 구간 계측 |
| RQ2. CMM-H에서 동기식 페이지 준비는 어떤 제약을 보이는가? | CMM-H sync-load의 순차 실행과 읽기 대기, 실제 NAND 읽기 수 |
| RQ3. 헬퍼 기반 선행 읽기는 읽기와 검색 처리를 중첩하고 지연을 줄이는가? | helper-prefetch vs sync-load 및 helper-immediate-wait, load–remaining 구간 중첩 |
| RQ4. 성능 변화가 읽기 감소 때문인가, 대기 은닉 때문인가, 혹은 다른 비용 때문인가? | 동일한 검색 작업량, 총 NAND 읽기 수, 잔여 대기 시간, CPU 비용, 재접근 가능성 |

**주장 범위:** CMM-H만의 보편적인 신규 현상을 입증하거나 SSD보다 CMM-H가 항상 빠르다는 결론을 내리는 실험이 아니다. 실제 프로세서의 OoO/MLP 및 CPU prefetch가 가능한 점을 인정하며, Cylon의 제약과 실제 CMM-H의 인터페이스 차이를 구분한다. 기존 IV-F는 읽기–읽기 중첩, IV-G는 Next-N 선행 읽기, IV-H는 데이터 배치와 읽기 병렬성의 상호작용을 다루므로 IV-A의 읽기–검색 처리 중첩 실험과 혼동하지 않는다.

## 2. 실험군 및 비교 방법

### 2.1 논문에 제시할 핵심 3개 버전

| 표기 | `--page_mode` | 읽기 방식 | 검색 스레드의 실행 순서 | 헬퍼 수 |
|---|---|---|---|---:|
| SSD-Async | `ssd-async` | Linux AIO, 4 KiB 읽기 | submit → 이전 페이지 remaining 처리 → wait → 현재 target 처리 | 0 |
| CMM-H-Load | `sync-load` | 검색 스레드의 동기식 page-start demand load | 동기 준비 완료 → remaining 처리 → target 처리 | 0 |
| CMM-H-Prefetch | `helper-prefetch` | 별도 헬퍼의 page-start demand load | 작업 게시 → remaining 처리 → 헬퍼 완료 확인 → target 처리 | 1 |

세 버전 모두 공통 `PQFlashIndex<T>::page_search()`를 사용한다. frontier, target, remaining, `use_ratio`, `page_visited`, 후보 갱신 및 종료 규칙은 동일해야 한다. 단, SSD는 읽은 페이지를 호스트 DRAM의 `sector_scratch`/`last_pages`에 보관하고 CMM-H는 페이지를 직접 참조하므로 물리적 데이터 보존 방식은 동일하지 않다.

### 2.2 원인 분석용 대조군 (코드 구현 완료)

| 표기 | `--page_mode` | 목적 | 우선순위 |
|---|---|---|---|
| CMM-H-HelperWait | `helper-immediate-wait` | 헬퍼 수, load 방식 및 작업 전달은 동일하게 유지하되 게시 직후 기다림. 읽기-연산 파이프라인 효과 분리 | 높음 |
| CMM-H-LateLoad | `late-load` | 별도 페이지 준비 없이 실제 target/remaining 데이터 사용 시 demand load. 일반적인 CMM-H 이식의 기준 | 높음 |
| SSD-Sync | `ssd-sync` | 동일한 SSD 읽기를 발행한 직후 완료 대기. SSD 내 파이프라인 효과 분리 | 높음 |
| CMM-H-LatePrepare | `late-prepare` | remaining 뒤 동일한 page-start load 수행. 접근 시점과 축출 영향 분석 | 선택 |

`sync-load`는 별도 SW prefetch API/헬퍼를 사용하지 않지만, target 연산 전 명시적으로 페이지를 동기 준비한다. 따라서 완전히 자연스러운 demand-load-only 방식이라고 부르면 안 된다. 논문 핵심 3개를 유지하더라도 `late-load`를 보조 기준으로 반드시 확인할 것을 권장한다. `late-load`가 더 빠르면 결과를 숨기지 않고 비교에 반영한다.

### 2.3 어떤 쌍을 비교할 것인가

| 비교 | 해석 |
|---|---|
| SSD-Sync → SSD-Async | SSD에서의 비동기 I/O 파이프라인 이득 |
| CMM-H-Load → CMM-H-Prefetch | 동기 페이지 준비를 비동기 헬퍼 준비로 변경한 전체 효과 (헬퍼 비용 포함) |
| CMM-H-HelperWait → CMM-H-Prefetch | 동일한 헬퍼를 사용한 상태에서 완료 대기 위치 변경의 효과 (주요 인과 대조군) |
| CMM-H-LateLoad → CMM-H-Prefetch | 일반적인 직접 demand load 대비 선행 읽기의 실제 유용성 |
| CMM-H-Load → CMM-H-HelperWait | 헬퍼의 작업 전달·스케줄링·동기화 및 실행 코어 차이의 영향 |
| SSD-Async ↔ CMM-H-Load / Prefetch | 서로 다른 접근 인터페이스와 파이프라인의 동작 비교. 장치·캐시 차이가 있으면 절대 지연의 원인을 인터페이스 하나로 귀속하지 않음 |

## 3. 고정할 실험 환경

기존 논문의 대표 설정을 최대한 유지하고 IV-A의 새로운 요소만 변경한다.

| 항목 | 설정 |
|---|---|
| 데이터셋 | BIGANN360M (주 실험); DEEP180M은 시간이 허용될 경우 재현 확인 |
| 인덱스 | 동일한 논리 그래프, Starling BNF 레이아웃, 동일한 실제 페이지/slot 순서 및 PQ 데이터 |
| BIGANN 레코드 | uint8 128차원, R=31, 256 B/record, 최대 16 records/4 KiB page |
| DEEP 레코드 | float32 96차원, R=31, 512 B/record, 최대 8 records/4 KiB page |
| PQ 크기 | 32 B/vector |
| 검색 | Page Search, L=300, K=10, L2, `use_ratio=1.0`, I/O limit 기본값(무제한) |
| 빔 너비 | W=1 우선; W=4 추가 확인 |
| 스레드 | 검색 T=1, 헬퍼 H=1 (helper 모드에서만; W에 따라 증가시키지 않음) |
| 쿼리 | 동일한 10,000개, 동일한 순서, 해당 데이터셋의 동일한 정답 파일 |
| 반복 | 각 조건 최소 3회, 실행 순서 교대; 변동이 크면 반복 추가 |
| CMM-H | Cylon+에서 동시 캐시 미스 처리를 지원하는 실제 사용 버전, 16 vCPU, CMM-H 96 GiB |
| CMM-H 장치 캐시 | **4,915 MiB, 16-way, FIFO** (기존 논문의 5% 설정) |
| NAND 모델 | 4 KiB, 40 µs 읽기, 8 channels, 64 LUNs; 기존 모델의 write/erase 및 LPN→PPA 규칙 유지 |
| Next-N | N=0 (`prefetch_degree=0`), FTL bypass OFF |
| 기타 검색 기능 | `mem_L=0`, node cache=0, SQ/reorder OFF |
| CPU 배치 | 검색 vCPU와 헬퍼 vCPU를 서로 다른 host pCPU에 고정, FTL/poller와도 분리; 동일 NUMA/SMT 조건 유지 |
| 초기 상태 | 각 측정 실행의 시작 시 동일한 cold-cache 절차; 쿼리마다 초기화하지 않음 |
| 타이밍 | 인덱스 적재·초기화·결과 저장은 제외. 측정 구간 내 쿼리 실행 전체 포함 |

**주의:** 현재 `docs/DEVICE_RUNS.md`의 32 MiB 캐시 설명은 기존 논문 및 `docs/IV-A_IMPLEMENTATION_PLAN.md`의 4,915 MiB와 다르다. 본 실험은 4,915 MiB로 통일한다. 32 MiB는 필요하면 별도의 스트레스/소규모 검증에만 사용하고 결과를 혼합하지 않는다.

### SSD 환경 선택 (본 실험 전 확정)

- 가능하면 동일한 FEMU NAND geometry/latency 및 호스트 환경의 NVMe SSD 모델을 사용해 모델 조건 차이를 최소화한다. 실제 SSD를 사용하는 경우 모델명, direct I/O, 펌웨어, 환경 및 장치 차이를 기록한다.
- 기본 SSD 구현은 `O_DIRECT` Linux AIO이며 장기 host page cache(`--ssd_cache_mib`)는 기본 0이다. Page Search가 필수적으로 사용하는 `sector_scratch` 및 `last_pages`는 그대로 유지한다.
- SSD와 CMM-H의 캐시 구조와 물리적 접근 수는 달라질 수 있다. SSD의 host FIFO 캐시를 추가로 사용할 경우 별도 실험군으로 명시하고 async/sync 동작 및 캐시 정책을 검증한다. 무조건 두 장치의 읽기 횟수나 성능이 동일해야 하는 것은 아니다.
- 현재 `run_gated.py`는 SSD에도 Cylon/FEMU 형식의 NAND snapshot을 요구한다. 실제 물리 SSD에는 그대로 사용할 수 없으므로 SSD 전용 gate/측정 경로를 구성하거나 별도로 실행한다. NVMe 명령 수·host read bytes를 NAND page reads라고 표기하지 않는다.

## 4. 전체 수행 순서 및 실험 매트릭스

| 단계 | 조건 | 통과/완료 기준 |
|---|---|---|
| E0 | 실제 Cylon+ page-start touch 검증 | cold main/helper에서 NAND 1회, 다른 line probe에서 추가 0회(조건 통제 시); DRAM 0/0 |
| E1 | 검색 결과/작업량 동일성 | 작은 fixture 재검증 및 실제 인덱스의 짧은 쿼리 smoke; 동일 query별 결과/논리 탐색 검증 |
| E2 | BIGANN360M, W=1, 10k queries, 6모드 × 3반복 = 18 runs | 주 실험 및 대조군 결과 확보 |
| E3 | BIGANN360M, W=4, 10k queries, 3모드 × 3반복 = 9 runs | 빔 너비 변경 시에도 성립하는지 확인 |
| E4 | E2/E3 대표 조건의 sampled trace | guest load–remaining overlap, 잔여 wait, host NAND trace (가능 시 SSD I/O trace) |
| E5 (선택) | DEEP180M, W=1, 핵심 3모드 × 3반복 = 9 runs | 레코드 크기 및 페이지 내 노드 수가 다른 조건에서 확인 |

W=1에서는 한 라운드에 새 frontier 페이지가 최대 하나이므로 배치 내 읽기–읽기 병렬성의 혼입을 최소화한다. 이전 페이지의 재접근과 다음 페이지의 읽기가 겹칠 가능성까지 제거하는 것은 아니다. W=4에서도 헬퍼는 1개로 고정하므로 헬퍼는 새 페이지들을 순차적으로 준비한다. W=4에서 병렬 SSD I/O와 헬퍼 1개의 순차 load를 같은 읽기 병렬성으로 해석하지 않는다.

**우선 실행할 본 실험:** BIGANN360M, W=1의 6개 모드. 시간이 제한되면 W=1의 핵심 3개와 `helper-immediate-wait`, `late-load`를 먼저 완료하고, SSD-Sync를 추가한다. W=4에서는 핵심 3개를 우선 실행하되, 중첩 효과가 크게 다르면 W=4의 `helper-immediate-wait`/`ssd-sync`도 추가한다. 데이터셋·W별 그래프를 무작정 확대하기보다 원인 분석에 필요한 결과를 우선한다.

## 5. E0 — 실제 CMM-H 페이지 준비 검증 (본 실험 전 필수)

### 5.1 확인할 가정

헬퍼의 1바이트 demand load가 CMM-H 장치 캐시 미스 시 4 KiB NAND 페이지 읽기를 발생시키고, 그 뒤 검색 스레드가 동일한 페이지의 다른 캐시라인을 읽을 때 해당 페이지가 여전히 장치 캐시에 상주한다면 추가 NAND 읽기가 없어야 한다. CPU의 L1/L2/LLC에 페이지 전체를 올리는 것과는 다르다.

코드: [`apps/page_prepare_microbench.cpp`](https://github.com/ohdh95/page-search/blob/2422e169fafca4dd63d6d0fc8297f07f64f54bc3/apps/page_prepare_microbench.cpp#L27-L45), [`scripts/analyze_e0.py`](https://github.com/ohdh95/page-search/blob/2422e169fafca4dd63d6d0fc8297f07f64f54bc3/scripts/analyze_e0.py).

### 5.2 실행 절차

1. Cylon+ 실행 바이너리/커밋, 장치 설정, NAND counter schema를 확인한다. CMM-H NUMA 노드와 일반 DRAM NUMA 노드, 검색/헬퍼 CPU를 확정한다.
2. 프로그램이 준비한 8 KiB backing에 대해 CMM-H 실제 PFN residency를 검증한다. `numa_alloc_onnode()` 성공 여부만으로 판단하지 않는다.
3. `E0_READY`에서 staging I/O 및 이전 요청을 drain한 후 검증된 방식으로 장치 캐시/EPT 상태를 cold로 만들고, CPU cache 상태 및 주소 접근이 검증을 우회하지 않는지 확인한다. 초기화 후 카운터 snapshot A를 기록한다.
4. `GO` 후 page-start load 수행. `E0_PREPARED`에서 snapshot B를 기록한다.
5. 캐시를 초기화하지 않고 `PROBE`를 전달해 검색 스레드가 같은 페이지의 다른 64 B line에 접근한다. `E0_MEASURED`에서 snapshot C를 기록한다.
6. `SAVE` 후 세 조건의 지연과 NAND count delta를 저장한다. 반복 및 페이지 주소를 바꾼 검증이 필요하면 별도 실행한다.

### 5.3 결과 표 (실측 후 작성)

| 조건 | First-touch NAND reads (B−A) | Different-line probe NAND reads (C−B) | 준비 시간 (µs) | Probe 지연 (ns/µs) | 기대값 | 판정 |
|---|---:|---:|---:|---:|---|---|
| CMM-H Main | TBD | TBD | TBD | TBD | 1 / 0 | TBD |
| CMM-H Helper | TBD | TBD | TBD | TBD | 1 / 0 | TBD |
| DRAM Main | TBD | TBD | TBD | TBD | 0 / 0 | TBD |

**중단 기준:** 첫 접근에서 NAND 읽기가 없거나, 동일 페이지의 두 번째 접근에서 추가 NAND 읽기가 발생하면 우선 CPU cache hit, 초기화 상태, EPT 및 장치 캐시 상태, PFN/LPN 매핑, 동일 페이지 재접근 여부를 확인한다. 배경 NAND 요청 또는 first-touch program이 카운터를 오염시키는지도 확인한다. 기대값을 확인하기 전에는 touch 수를 NAND 읽기 수로 대체하거나 실제 prefetch 동작을 검증했다고 결론내리지 않는다.

가능하면 추가로 cache-set conflict를 유도한 두 페이지와 conflict가 없는 두 페이지를 비교한다. 이전 페이지와 다음 페이지가 충돌하면 remaining 처리에서 이전 페이지를 재읽을 수 있음을 별도 확인한다. 실제 PFN→LPN/PPA/cache-set 매핑을 사용해야 하며, 애플리케이션 page ID만으로 매핑을 추정하지 않는다.

## 6. E1 — 검색 동등성 및 실행 정확성 검증

저장소의 `docs/VALIDATION.md`에는 host RAM에서 CTest 8/8, 원본 대비 IV-A 10,584개 비교 통과 기록이 있다. 이는 기능 및 실행 순서 검증 기록이지 실제 CMM-H 성능 측정 결과는 아니다.

### 6.1 재빌드 및 기존 테스트

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j4
ctest --test-dir build --output-on-failure
```

기존의 reference SSD 실행 파일/동결 코드와 공통 검색 루프의 SSD/CMM-H 모드 결과가 일치하는지 확인한다. SSD AIO에서는 완료 이벤트 개수뿐 아니라 각 이벤트의 읽기 결과(`res`가 요청 길이와 일치, `res2` 확인)를 검사하도록 보완하는 것을 권장한다. short read/실패를 정상 페이지로 사용하지 않아야 한다.

### 6.2 실제 인덱스 smoke test

전체 인덱스에 대해 동일한 소수 쿼리(예: 기존 순서의 처음 16~100개, 동일 ground truth 부분집합)로 모든 실행 모드를 점검한다. 필요하면 `--search_trace --trace_first 0 --trace_count 16`을 사용한다.

| 검증 항목 | 기준 |
|---|---|
| 결과 ID 및 exact distance | query별 Top-K와 거리 일치 (동일 CPU/빌드/연산 경로에서 가능하면 bit-exact) |
| Recall@10 | 동일 (Recall만 일치하는 것은 충분하지 않음) |
| 논리 검색 경로 | frontier 페이지 ID/target/slot, remaining exact/이웃 확장 순서, `algorithm_digest` 일치 |
| 검색 작업량 | logical page requests, target/remaining/extra-expand, PQ/exact distance count 일치 |
| 헬퍼 동작 | helper 모드에서 실제 별도 CPU에 고정, 검색 연산을 수행하지 않으며 target 사용 전에 wait 완료 |
| 인덱스 | 원본 그래프 파일/읽기 전용 데이터 무결성; 이웃 필터링은 scratch 사용 |
| 실제 NAND count | 모드 간 동일성을 요구하는 알고리즘 검증 항목은 아님. 성능 실험에서 차이의 원인 분석 |

`algorithm_digest`는 대규모 실행에서 빠른 비교용이며 충돌 없는 증명은 아니므로 작은 trace에서는 실제 이벤트 시퀀스도 비교한다. SSD graph와 CMM-H staging 원본 파일이 동일한 바이너리 및 매핑임을 기존 체크섬 또는 별도 검증으로 확인한다. 매니페스트의 경로 문자열만 일치하는 것으로 충분하지 않다.

## 7. E2/E3 — 본 실험 실행 방법

### 7.1 공통 설정 및 실행 예시

아래는 현재 저장소의 CLI 기준 예시이다. 실제 경로와 NUMA/CPU 번호로 치환한다. 장치 및 계측에 맞는 controller hook은 별도로 연결해야 한다.

```bash
export OMP_NUM_THREADS=1 OMP_DYNAMIC=FALSE OMP_WAIT_POLICY=PASSIVE
export MKL_NUM_THREADS=1 MKL_DYNAMIC=FALSE OPENBLAS_NUM_THREADS=1 KMP_BLOCKTIME=0

BIN=./build/page_search
PREFIX=/data/bigann360m-bnf
CMMH_GRAPH=/data/bigann360m-bnf_disk.index
SSD_GRAPH=/mnt/ssd/bigann360m-bnf_disk.index
QUERY=/data/query-10000.u8bin
GT=/data/groundtruth-10000.bin
MAIN_CPU=0
HELPER_CPU=1
CMMH_NODE=1
W=1
mkdir -p results

COMMON=( --data_type uint8 --dist_fn l2 --index_layout partition
  --index_path_prefix "$PREFIX" --query_file "$QUERY" --gt_file "$GT"
  -T 1 -W "$W" -K 10 -L 300 --use_ratio 1.0
  --num_nodes_to_cache 0 --mem_L 0 --use_sq 0
  --search_first_cpu "$MAIN_CPU"
  --measurement_wait_for_go --measurement_wait_for_save )

# SSD-Async: GO/SAVE gate 연결 필요
"$BIN" "${COMMON[@]}" --storage_backend ssd --page_mode ssd-async \
  --disk_file_path "$SSD_GRAPH" --result_path results/W1-r1-ssd-async

# CMM-H-Load: GO/SAVE gate 연결 필요
"$BIN" "${COMMON[@]}" --storage_backend cmmh --page_mode sync-load \
  --disk_file_path "$CMMH_GRAPH" --cmmh_numa_node "$CMMH_NODE" \
  --result_path results/W1-r1-sync-load

# CMM-H-Prefetch: GO/SAVE gate 연결 필요
"$BIN" "${COMMON[@]}" --storage_backend cmmh --page_mode helper-prefetch \
  --disk_file_path "$CMMH_GRAPH" --cmmh_numa_node "$CMMH_NODE" \
  --page_helper_cpu "$HELPER_CPU" --result_path results/W1-r1-helper-prefetch
```

위 세 명령은 동작 설명용이며, 실제 반복 실행에는 아래 gate controller/matrix runner 사용을 권장한다. `GO` 및 `SAVE`를 검증 없이 입력하면 장치 설정이나 NAND count가 보장되지 않는다. `--page_mode`를 생략하면 legacy 모드가 선택될 수 있으므로 반드시 명시한다.

대조군은 동일 명령에서 `--page_mode`만 `ssd-sync`, `helper-immediate-wait`, `late-load`, `late-prepare`로 변경한다. 헬퍼 모드에만 `--page_helper_cpu`를 사용한다. 기존 `--cmmh_beam_workers` 옵션은 IV-A 모드에 사용하지 않는다.

### 7.2 실험 매트릭스 자동 실행

[`configs/iv-a.example.json`](https://github.com/ohdh95/page-search/blob/2422e169fafca4dd63d6d0fc8297f07f64f54bc3/configs/iv-a.example.json)을 복사해 `binary`, `index_prefix`, `cmmh_graph`, `ssd_graph`, `query_file`, `ground_truth`, `input_provenance`, `hooks`, `main_cpu`, `helper_cpu`, `cmmh_node`를 실제 환경에 맞게 설정한다.

E2 설정의 주요 값:

```json
{
  "modes": ["sync-load", "helper-prefetch", "helper-immediate-wait", "late-load", "ssd-async", "ssd-sync"],
  "widths": [1],
  "lists": [300],
  "use_ratio": 1.0,
  "repetitions": 3,
  "trace_count": 0,
  "expected_query_count": 10000
}
```

위 JSON은 기존 config에 반영할 일부 필드이지 독립적으로 실행 가능한 전체 config가 아니다. E3은 `widths: [4]`, `modes: ["ssd-async", "sync-load", "helper-prefetch"]`로 별도 구성한다.

```bash
# 실행 명령만 생성 (장치 미실행)
python3 scripts/run_iv_a.py --config configs/iv-a-w1.json --output results/w1-plan

# 실제 실행 (검증된 외부 hooks가 연결되고 runner의 snapshot 규약을 지원할 때)
python3 scripts/run_iv_a.py --config configs/iv-a-w1.json --output results/w1-performance --execute
```

- output 디렉터리는 실행마다 새롭게 생성한다. 반복 순서는 runner가 홀수/짝수 반복에서 교대한다.
- SSD가 물리 장치인 경우 앞서 설명한 별도의 SSD controller/실행 경로를 사용한다.
- `run_iv_a.py`는 기존 입력 provenance를 보존하지만 전체 인덱스 해시를 재계산하지 않는다. `git status`, 실제 빌드/장치 커밋과 패치, 입력 파일 동일성은 별도 검증한다.
- `run_gated.py`가 확인하는 `next_n_verified`, `cpu_pinning_verified`, `residency_verified` 등은 실제 외부 검증 결과여야 한다. 상수 `true`를 반환하는 hook은 사용하지 않는다. 현재 스키마가 확인하지 않는 cache capacity, associativity, FIFO, NAND latency/geometry, cold-cache 상태, CPU pinning 근거도 실제 launch/config/trace로 남긴다.
- `GO` 전 초기 staging 및 background 작업 완료, cache/EPT 초기화, 필요한 snapshot 수집을 끝낸다. `SAVE` 전 마지막 snapshot 수집 및 필요한 outstanding 작업 처리를 마친다. 동일한 counter generation에서 before/after를 빼고, 검색 중 counter/cache를 초기화하지 않는다.

## 8. 측정 지표 및 계산 방법

### 8.1 필수 지표

| 지표 | 단위 | 출처 | 용도 |
|---|---|---|---|
| Mean / P50 / P95 / P99 search latency | ms/query | `_queries.csv`: `latency_us` | 전체 지연 및 tail |
| Recall@10 | % | `_metadata.json`, query CSV | 정확도 일치 확인 |
| Logical page requests | pages/query | `logical_page_requests` | 동일 검색 작업량 검증 (NAND reads와 다름) |
| Total NAND reads | reads/query | Cylon/FEMU before-after model-issue counters | 실제 모델상 NAND 비용 비교 |
| Exact/PQ distance counts | counts/query | `exact_distance_count`, `pq_distance_count` | 동일 연산량 검증 |
| Target/remaining/extra-expand count | counts/query | `seed_expand_count`, `remaining_node_count`, `extra_expand_count` | Page Search 작업량 검증 |
| Prepare/submit elapsed | µs/query | `prepare_or_submit_us` | 동기 준비 vs 비동기 게시 비용 |
| Exposed completion wait | µs/query | `wait_us` | 읽기 완료 확인에 노출된 대기 시간 |
| Remaining processing elapsed | µs/query | `previous_page_us` | 중첩 가능한 검색 처리 구간 (메모리 대기 포함) |
| Target processing elapsed | µs/query | `seed_expand_us` | 목표 노드 처리 구간 (메모리 대기 포함) |
| Main/helper CPU time | µs/query | `search_thread_cpu_us`, `helper_cpu_us` | 추가 CPU 자원 비용 |
| Load–remaining overlap | µs/query, % | `_trace.csv` + `analyze_iv_a.py` | 소프트웨어 실행 구간 중첩 확인 |

`page_touch_count`, `n_ios`, `n_4k` 등은 논리 요청/준비 횟수이지 NAND 읽기 횟수가 아니다. CPU 캐시라인 hit, device cache hit, 재접근 및 축출 여부에 따라 actual NAND count와 달라진다. 헬퍼가 발생시킨 read도 총 NAND read에 포함되며, 현재 Cylon에서 이를 demand category만으로 main/helper 기원별로 구분할 수 없다. Next-N이 0이라고 해서 헬퍼 선행 읽기가 실행되지 않았다는 뜻도 아니다.

### 8.2 검색 지연 breakdown (경과 시간 기준)

쿼리별로 다음처럼 합이 정확히 전체 시간과 일치하도록 정리한다.

```text
T_total = T_prepare_or_submit + T_previous + T_cached + T_wait + T_seed + T_other
T_other = T_total - (T_prepare_or_submit + T_previous + T_cached + T_wait + T_seed)
T_exposed_preparation = T_prepare_or_submit + T_wait
```

- `T_exposed_preparation`은 **준비/발행 및 완료 대기 구간**의 합이다. NAND service time이나 순수 I/O wait와 동일하지 않다. `sync-load`는 준비 시간에 load 대기가 포함되지만, helper/SSD-async는 주로 제출 비용과 남은 완료 대기가 포함된다.
- `T_previous`와 `T_seed`는 거리 계산, PQ 조회, 후보 처리 외에 CMM-H 직접 메모리 접근 및 추가 미스 대기를 포함할 수 있다. 순수 computation time이라고 표기하지 않는다.
- `T_cached`는 별도 node cache 비활성화로 거의 없을 수 있지만 계측된 값을 보존한다. `T_other`는 후보 선택, 초기화, 최종 정렬, 기타 계측/관리 비용 등을 포함한다.
- 중첩된 읽기 시간을 stacked bar에 별도 더하지 않는다. wall-clock elapsed의 중복 계산이 된다. helper CPU time 또한 검색 wall time에 더하지 않는다.
- 현재 trace가 꺼져 있어도 기본 phase/digest 계측은 남는다. 비교군에서 동일하게 사용하고 성능 차이가 매우 작으면 계측 최소화 빌드로 민감도를 확인할 수 있다.

### 8.3 읽기-검색 처리 중첩 (E4)

각 쿼리, 라운드에서 `main_read_start/end` 또는 `helper_read_start/end` 구간의 합집합을 R, `previous_start/end` 구간의 합집합을 C라고 정의한다.

```text
Overlap_time = |R ∩ C|
Overlap_ratio = |R ∩ C| / |R| × 100 (%)
```

W>1에서 여러 load 구간이 겹칠 경우 합집합을 사용하며, 분모가 0이면 N/A로 표시한다. 전체 샘플 중첩 비율은 `Σ overlap_time / Σ load_union_time`으로 계산한다. `sync-load`, `helper-immediate-wait`, `late-prepare`에서는 해당 준비 구간과 remaining이 겹치지 않아야 한다. `late-load`는 별도 page-start load 이벤트가 없으므로 이 지표는 N/A이다.

**중요한 측정 범위:** 현재 구현은 guest의 load 호출과 remaining 처리 경과 시간의 교집합을 구한다. 이는 NAND 서비스와 유효 CPU 연산의 정확한 교집합이 아니다. `remaining` 중 재접근 대기가 있거나 헬퍼가 device cache hit를 처리할 수도 있다. 정확한 NAND–CPU 연산 중첩을 보고하려면 host NAND service timestamp와 guest 실행 timestamp의 clock domain을 보정하고 요청의 origin 및 연산/대기 구간을 식별해야 한다. 보정 전에는 host와 guest 시간을 직접 뺄 수 없으며, 양쪽 trace를 별도로 제시한다.

SSD의 `io_submit()`~`io_getevents()` 경과 시간도 실제 SSD I/O 서비스 구간이 아니다. SSD에서 실제 중첩 비율을 제시하려면 동일 시간 기준의 block I/O issue/complete 또는 검증된 장치 trace를 수집해 논리 요청/완료에 대응시킨다. 수집하지 못하면 SSD는 비동기 파이프라인 구조와 async/sync 성능 변화만 제시하고 실제 중첩 시간은 N/A로 표시한다.

### 8.4 CPU 비용 및 추가 분석

```text
T_CPU_total = T_CPU_main + T_CPU_helper
Latency reduction (%) = (Latency_baseline - Latency_test) / Latency_baseline × 100
Speedup = Latency_baseline / Latency_test
NAND read reduction (%) = (NAND_baseline - NAND_test) / NAND_baseline × 100
```

주요 baseline은 CMM-H-Load이고, 인과 분석은 CMM-H-HelperWait 및 CMM-H-LateLoad도 각각 기준으로 계산한다. CPU time은 guest thread CPU time이며, VM-exit/KVM/QEMU/FTL/poller의 host CPU 비용을 포함하지 않는다. 필요하면 외부에서 host vCPU/FTL/poller CPU 사용량을 측정하고 별도 항목으로 보고한다. 실제 CMM-H prefetch API 자체가 별도 helper CPU를 사용한다는 주장은 하지 않는다.

## 9. E4 — trace 및 시간 분석 실행

성능 측정은 trace OFF로 진행한다. trace는 별도 실행으로 같은 쿼리 순서와 cache 초기화 규칙을 사용한다. 예를 들어 초기/중기/후기 대표 샘플을 수집하려면 10,000개 쿼리 전체를 같은 순서로 실행하되 `trace_first` 및 `trace_count`만 변경해 각각 기록한다. 일부 쿼리만 따로 실행하면 cache warming 상태가 달라질 수 있다.

```text
초기:  trace_first=0,    trace_count=16
중기:  trace_first=4992, trace_count=16
후기:  trace_first=9984, trace_count=16
```

`--search_trace --trace_first 4992 --trace_count 16` 또는 별도 config의 해당 필드를 설정한다. 우선 W=1의 `sync-load`, `helper-prefetch`, `helper-immediate-wait`에 대해 수집하고, SSD와 W=4는 필요에 따라 확장한다. 샘플 trace의 지연을 trace OFF 전체 성능 값으로 대체하지 않는다.

```bash
# 동일 조건 비교 및 NAND snapshot 결합 (실제 evidence 파일 사용)
python3 scripts/analyze_iv_a.py \
  --stem results/W1-r1-helper-prefetch_300 \
  --compare results/W1-r1-sync-load_300 \
  --nand-before /path/to/before-evidence.json \
  --nand-after /path/to/after-evidence.json \
  --output results/W1-r1-helper-prefetch-summary.json
```

현재 분석기는 query 수·W/L/K/use_ratio·검색 작업량·digest·Top-K 파일 일치, counter 설정/세대/합계 등을 검사한다. NAND snapshot이 없는 물리 SSD는 before/after 옵션을 빼고 분석한다. `nand_compute_overlap`은 실제 clock calibration을 하지 않은 상태에서 `null`로 남긴다.

## 10. 결과 저장 및 집계 형식

각 반복 실행의 raw output, trace 및 counter를 덮어쓰지 않고 저장한다.

```text
results/
  environment/                 # Cylon commit/patches, launch args, NUMA/PFN/CPU pinning, input provenance
  e0/                          # 준비 microbench, before/after/probe counters
  e1/                          # 기능/smoke 검증 결과
  w1-performance/              # trace OFF, 6 modes × 3 repetitions
    manifest.json
    W1-r1-sync-load_300_queries.csv
    W1-r1-sync-load_300_metadata.json
    W1-r1-sync-load_300_idx_uint32.bin
    W1-r1-sync-load_300_dists_float.bin
    W1-r1-sync-load_300_summary.json
    W1-r1-sync-load-control/    # gate evidence, status, stdout
    ...
  w4-performance/
  traces/                      # 별도 traced run
  analysis/
    runs.csv                   # 반복별 요약
    aggregated.csv             # 모드/W별 통계
    equivalence.csv            # query 작업량 및 결과 검증
    figures/                   # 논문용 결과 PDF/PNG/SVG 등
```

`runs.csv` 권장 컬럼:

```text
dataset,W,L,K,use_ratio,mode,repeat,query_count,recall10_pct,
mean_latency_us,p50_us,p95_us,p99_us,logical_pages_per_query,nand_reads_per_query,
exact_cmps_per_query,pq_cmps_per_query,remaining_nodes_per_query,
prepare_submit_us,remaining_us,wait_us,target_us,cached_us,other_us,
main_cpu_us,helper_cpu_us,trace_enabled,cache_mib,device_commit,source_commit
```

모드별 각 반복의 10k query mean을 먼저 계산한 후 반복 평균 및 표준편차(또는 범위)를 보고한다. P95/P99도 반복별 산출 및 반복 간 변동을 함께 기록한다. 동일 query ID를 사용한 paired 차이 및 warmup 구간별 차이는 보조 분석으로 사용할 수 있다. 동일한 10k 쿼리를 여러 번 실행한 것을 서로 독립적인 30k 샘플로 간주해 통계적 확신을 과장하지 않는다.

## 11. 결과 정리용 표 (측정값 입력 양식)

### 표 A. BIGANN360M, W=1 — 전체 성능 및 작업량

| Mode | Recall@10 (%) | Mean latency (ms/query) | P99 (ms/query) | Logical pages/query | NAND reads/query | Exact distances/query | PQ distances/query | Main CPU (ms/query) | Helper CPU (ms/query) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| SSD-Async | TBD | TBD | TBD | TBD | TBD/N/A | TBD | TBD | TBD | 0 |
| SSD-Sync | TBD | TBD | TBD | TBD | TBD/N/A | TBD | TBD | TBD | 0 |
| CMM-H-Load | TBD | TBD | TBD | TBD | TBD | TBD | TBD | TBD | 0 |
| CMM-H-Prefetch | TBD | TBD | TBD | TBD | TBD | TBD | TBD | TBD | TBD |
| CMM-H-HelperWait | TBD | TBD | TBD | TBD | TBD | TBD | TBD | TBD | TBD |
| CMM-H-LateLoad | TBD | TBD | TBD | TBD | TBD | TBD | TBD | TBD | 0 |

동일한 조건에서 Recall/논리 페이지/거리 계산 작업량을 확인한다. NAND counts가 다른 경우에는 cache eviction, 재접근 및 접근 시점의 차이를 분석한다. SSD NAND count를 확보하지 못하면 N/A로 두고 SSD host I/O를 다른 컬럼으로 기록한다.

### 표 B. BIGANN360M, W=1 — 실행 구간 breakdown 및 중첩

| Mode | Prepare/submit (µs/query) | Remaining (µs/query) | Wait (µs/query) | Target (µs/query) | Other incl. cached (µs/query) | Guest load–remaining overlap (µs/traced query) | Overlap (%) |
|---|---:|---:|---:|---:|---:|---:|---:|
| SSD-Async | TBD | TBD | TBD | TBD | TBD | N/A¹ | N/A¹ |
| SSD-Sync | TBD | TBD | TBD | TBD | TBD | N/A¹ | N/A¹ |
| CMM-H-Load | TBD | TBD | TBD | TBD | TBD | TBD (0 기대) | TBD (0 기대) |
| CMM-H-Prefetch | TBD | TBD | TBD | TBD | TBD | TBD | TBD |
| CMM-H-HelperWait | TBD | TBD | TBD | TBD | TBD | TBD (0 기대) | TBD (0 기대) |
| CMM-H-LateLoad | TBD | TBD | TBD | TBD | TBD | N/A | N/A |

¹ SSD I/O의 실제 구간을 별도로 수집/검증한 경우에만 SSD I/O–remaining 지표를 별도 열에 제시한다. 서로 다른 의미의 지표를 같은 수치로 혼합하지 않는다. `T_other incl. cached`는 이 표에서만 두 항목을 합친 값이다.

### 표 C. 중첩 효과와 빔 너비

| W | 비교 (baseline → test) | Latency reduction (%) | NAND reads change (%) | Main + helper CPU change (%) | 비고 |
|---:|---|---:|---:|---:|---|
| 1 | SSD-Sync → SSD-Async | TBD | TBD/N/A | TBD | SSD 파이프라인 |
| 1 | CMM-H-Load → CMM-H-Prefetch | TBD | TBD | TBD | 주 비교 |
| 1 | CMM-H-HelperWait → CMM-H-Prefetch | TBD | TBD | TBD | 동일 헬퍼 비교 |
| 1 | CMM-H-LateLoad → CMM-H-Prefetch | TBD | TBD | TBD | 일반 직접 접근 대비 |
| 4 | CMM-H-Load → CMM-H-Prefetch | TBD | TBD | TBD | 빔 너비 영향 |

NAND reads change는 `(test−baseline)/baseline×100`으로 정의해 양수는 증가로 표기한다. Latency reduction은 반대로 양수가 개선이다. 혼동 방지를 위해 그래프 축 및 표에 부호 의미를 명시한다.

## 12. 논문 IV-A절에 넣을 그림과 표

**권장 최종 구성: 개념도 1개 + 검색 지연 breakdown 1개 + 작은 검증 표 1개.** 중첩 결과는 공간에 따라 두 번째 결과 그림으로 추가하거나 검증 표에 포함한다. 전체 raw 결과는 별도 자료로 유지한다.

### 그림 1. SSD와 CMM-H에서의 Page Search 실행 방식 비교 (개념도)

```text
동일 라운드: 다음 frontier 확정 후

(a) SSD-Async
SSD I/O     : [--------- Read next page ----------]
Search      : [----- Previous remaining -----][wait][Target]

(b) CMM-H-Load
Search      : [----- Sync load -----][--- Previous remaining ---][Target]

(c) CMM-H-Prefetch
Helper      : [--------- Load next page ---------]
Search      : [----- Previous remaining -----][wait][Target]
```

- 시간축의 막대 길이는 개념적인 예시이며 실측 비율이 아니다.
- (a)/(c)에서 읽기와 remaining의 중첩, (b)에서 동기 준비로 인한 직렬 실행을 강조한다.
- CMM-H Prefetch는 실제 prefetch API가 아니라 별도 헬퍼의 demand load임을 그림 또는 본문에 명시한다.

국문 캡션: **SSD 및 CMM-H에서의 Page Search 실행 방식 비교.**  
영문 캡션: *Comparison of Page Search execution strategies on SSD and CMM-H.*

### 그림 2. 실행 방식별 평균 검색 지연 breakdown (핵심 결과)

- X축: SSD-Async, CMM-H-Load, CMM-H-Prefetch. 필요하면 동일 그림에 SSD-Sync, CMM-H-HelperWait, CMM-H-LateLoad를 보조 막대로 제시하거나 별도 패널에 배치한다.
- Y축: Mean search latency (ms/query), 0부터 시작. W=1 주 결과; W=4는 별도 패널 또는 작은 표로 제시한다.
- 누적 막대 구성: Prepare/submit, Remaining processing, Completion wait, Target processing, Other (cached 포함 가능). 전체 높이에 반복 간 표준편차 또는 범위를 표시하고 어떤 오차막대인지 명시한다.
- 각 막대의 합이 `latency_us`의 평균과 일치하도록 계산한다. overlap은 별도의 경과 시간으로 더하지 않는다.
- `helper-immediate-wait` 결과를 포함하면 동일 헬퍼에서 완료 대기 시점 변경에 따른 효과를 직접 보여줄 수 있다. `late-load`를 포함하면 일반적인 직접 접근과 비교할 수 있다.
- `Remaining processing`과 `Target processing`에는 메모리 접근 대기가 포함될 수 있으므로 `Pure computation`이라고 표기하지 않는다.

국문 캡션: **Page Search 실행 방식별 평균 검색 지연 및 단계별 소요 시간.**  
영문 캡션: *Mean search latency and phase-wise breakdown across Page Search execution strategies.*

### 그림 3 (선택). 읽기-검색 처리 중첩과 잔여 대기

- 패널 (a): CMM-H-Load, CMM-H-HelperWait, CMM-H-Prefetch의 guest load–remaining overlap ratio (%). 별도 trace 실행의 결과임을 명시한다.
- 패널 (b): 동일 모드의 Prepare/submit 및 Completion wait 시간 (µs/query) 또는 remaining 구간 대비 노출된 대기 시간.
- 필요하면 W=1의 실제 representative round 타임라인을 함께 제시한다. 대표 라운드 선택 기준(예: 초기/중기/후기, load duration 분위수)을 명시하고 가장 유리한 예시만 선택하지 않는다.
- SSD의 실제 I/O 중첩 값은 계측이 확보된 경우에만 별도 패널에 넣는다. NAND service overlap과 guest load overlap을 구분한다.

국문 캡션: **CMM-H에서의 페이지 준비와 이전 페이지 처리 간 중첩 및 완료 대기 시간.**  
영문 캡션: *Overlap between page preparation and previous-page processing and exposed completion wait on CMM-H.*

### 논문용 작은 표. 동일 검색 작업량 및 NAND reads

| Mode | Recall@10 | Logical page requests/query | NAND reads/query | Exact/PQ comparisons/query |
|---|---:|---:|---:|---:|
| SSD-Async | TBD | TBD | TBD/N/A | TBD/TBD |
| CMM-H-Load | TBD | TBD | TBD | TBD/TBD |
| CMM-H-Prefetch | TBD | TBD | TBD | TBD/TBD |
| CMM-H-HelperWait (필요시) | TBD | TBD | TBD | TBD/TBD |
| CMM-H-LateLoad (필요시) | TBD | TBD | TBD | TBD/TBD |

모드 간 검색 작업량이 일치한다는 증거와 실제 NAND 읽기 횟수가 변했는지를 함께 제시한다. NAND reads가 같다고 가정하지 않는다. CPU 비용이 의미 있게 증가할 경우 본문이나 보조 표에 반드시 제시한다.

## 13. 결과 해석 기준 (예상 결과가 아닌 의사결정 규칙)

| 실제 관찰 결과 | 가능한 해석 및 후속 확인 |
|---|---|
| Prefetch의 latency↓, NAND reads 유사, 작업량 동일, overlap>0, exposed preparation↓ | 읽기 대기 은닉이 주된 개선 원인이라는 해석을 지지. helper-immediate-wait와도 비교해 확인 |
| Prefetch의 latency↓, NAND reads↓ | 캐시 재사용/접근 순서 변화에 따른 읽기 감소도 기여할 수 있음. 모두 중첩 효과로 귀속하지 않음 |
| Prefetch의 latency↓, NAND reads↑ | 읽기 증가에도 실행 중첩으로 대기를 줄였을 가능성. 재접근/축출 및 helper 비용 분석 |
| Prefetch의 latency 유사 또는 증가, overlap이 작음 | remaining 처리 시간이 짧거나 헬퍼 wakeup·통신 비용이 큼. 읽기 은닉 가능 구간과 실제 시작 지연 분석 |
| overlap이 큰데 latency 개선이 작음 | remaining의 메모리 대기, 추가 NAND miss, 완료 동기화, CPU/FTL 경합 등을 확인 |
| CMM-H-LateLoad가 가장 빠름 | 별도 준비 touch의 중복 비용/캐시 상태 영향 가능. 선행 읽기의 유용성이 조건에 의존한다고 보고 |
| W=4에서 경향 변화 | 여러 frontier의 읽기 수, SSD read–read 병렬성, 헬퍼의 순차 준비 및 캐시 충돌의 혼입 분석 |
| Recall/Top-K/논리 작업량 불일치 | 동일 알고리즘 비교가 아님. 원인을 해결하기 전 성능 결과 해석 중단 |

읽기 시간과 remaining 구간 길이의 관계를 이해하기 위한 단순 모델:

```text
직렬 실행: T_serial ≈ T_read + T_remaining
이상적 중첩: T_pipeline ≈ max(T_read, T_remaining)
숨길 수 있는 대기 시간 ≈ min(T_read, T_remaining)
```

이는 제출/깨우기/동기화/재접근/경합 비용이 없고 두 구간이 같은 시점에 시작한다는 이상적 모델이다. 실측 결과에 수치를 강제로 맞추지 않는다. 실제 중첩 이득은 준비 요청 발행 지연, cache hit, device service/queueing 및 remaining 구간의 실제 메모리 대기에 따라 달라진다.

## 14. IV-A절 서술 순서 및 결과 문장 틀

1. **배경:** Starling의 SSD Page Search 파이프라인과 다음 frontier 읽기/이전 remaining 처리의 중첩을 설명한다.
2. **문제:** SSD 비동기 I/O를 CMM-H의 동기식 load 기반 준비 경로로 대체하면 소프트웨어에서 명시적으로 읽기와 연산을 분리하기 어렵고, 현재 Cylon에서 fault 처리 중 해당 vCPU 실행이 중단됨을 설명한다.
3. **완화 방식:** 실제 CMM-H의 명시적 선행 읽기 기능을 선행 연구로 설명하고, 실험은 해당 API가 아닌 별도 헬퍼 demand load를 통해 실행 방식을 모사했음을 명시한다.
4. **실험 방법:** 동일 그래프/BNF/PQ/쿼리, L=300, K=10, T=1, W=1 (및 W=4), Next-N OFF, 헬퍼 H=1, 장치 설정, 핵심 3모드와 필요한 대조군을 설명한다.
5. **결과:** 검색 지연 breakdown, 실제 NAND reads, 논리 작업량/Recall, guest load–remaining overlap 및 대조군 비교를 근거로 기술한다.
6. **해석과 한계:** 읽기 감소와 대기 은닉을 구분하고, 추가 CPU 자원 및 에뮬레이션 제약을 명시한다. 이후 절에서 NAND 읽기 수와 읽기–읽기 병렬화를 분석한다는 연결 문장을 작성한다.

### 결과 문장 틀 (측정 후 확인된 경우에만 사용)

> 동일한 검색 조건에서 세 구성의 Recall@10은 [값]이었으며, 쿼리당 논리적 페이지 요청 수와 거리 계산 횟수는 [동일 여부]였다. CMM-H의 동기식 페이지 준비 방식에서는 다음 페이지의 읽기가 완료된 이후 이전 페이지에 대한 검색 처리가 수행되었지만, 헬퍼 기반 선행 읽기 방식에서는 두 처리 구간을 중첩할 수 있었다. 이에 따라 평균 검색 지연은 [Load 값] ms에서 [Prefetch 값] ms로 [감소율]% [감소/증가]하였다. 동일한 헬퍼를 사용하면서 읽기 완료를 즉시 기다리는 조건과 비교했을 때 [실측 결과]였으며, 쿼리당 NAND 읽기 수는 [Load 값] 및 [Prefetch 값]이었다. [읽기 수/노출된 대기/CPU 비용/재접근 결과를 종합한 원인 분석].

지연 감소 및 NAND reads 유사성이 실제로 확인된 경우에는 다음과 같이 연결할 수 있다.

> 이러한 결과는 SSD 기반 ANNS에서 사용되던 읽기-연산 중첩 기법을 CMM-H에 적용할 때 접근 인터페이스의 차이를 고려해야 하며, 선행 읽기를 통해 검색 경로에 노출되는 NAND 읽기 대기 비용을 완화할 수 있음을 보여준다. 다음 절부터는 CMM-H 환경에서 NAND 읽기 수를 줄이는 데이터 배치와 독립적인 NAND 읽기를 중첩하는 요청 실행 방식의 효과를 각각 분석한다.

효과가 작거나 개선이 없을 경우에도 결과를 삭제하지 않는다. 해당 조건에서 중첩 가능한 remaining 작업량 또는 준비 오버헤드가 성능 이득을 제한하는 것으로, 실제 측정 지표로 뒷받침할 수 있는 범위 내에서 서술한다.

### 금지할 해석

- 실제 CMM-H의 하드웨어/장치 prefetch API 성능을 측정했다고 표현하지 않는다.
- CMM-H 또는 모든 load/store 인터페이스에서 읽기-연산 중첩이 원천적으로 불가능하다고 주장하지 않는다.
- SSD와 CMM-H의 절대 지연 차이를 소프트웨어 오버헤드 하나로 귀속하지 않는다.
- guest load–remaining overlap을 실제 NAND 서비스–순수 CPU 연산 중첩이라고 표기하지 않는다.
- 기존 IV-F의 57.39% 감소 결과나 IV-H의 데이터 배치 상호작용 결과를 새 Page Search 실험 결과로 재사용하지 않는다.

## 15. 실행 전 최종 체크리스트

- [ ] 기존 논문 설정과 불일치하는 32 MiB 설명 수정; 본 실험 4,915 MiB 확정.
- [ ] 현재 Cylon+ commit/patches, FTL/poller, NAND 설정, Next-N=0, cold-cache/EPT reset 절차 검증.
- [ ] SSD의 실제/에뮬레이션 환경 및 counter/trace 지원 범위 확정.
- [ ] SSD AIO completion `res/res2` 검증 보완 또는 실패/short-read 위험 통제.
- [ ] 동일한 graph 및 partition/PQ/query/GT provenance 확인.
- [ ] 별도 guest vCPU 및 host pCPU 배치 확인.
- [ ] E0 main/helper/DRAM NAND microbench 통과.
- [ ] E1 원본 동등성 테스트와 실제 인덱스 smoke 통과.
- [ ] W=1 trace OFF 10k 본 실험 및 대조군 반복 실행.
- [ ] W=4 대표 3모드 실행 (필요에 따라 대조군 추가).
- [ ] 별도 trace 실행에서 중첩 및 완료 대기 검증.
- [ ] 총 NAND reads, 논리 작업량, guest/host CPU 비용 구분하여 저장.
- [ ] 모든 결과의 raw data 및 반복별/집계 통계 보존.
- [ ] 측정값을 이용해 IV-A의 그림/표 작성, 초록·서론·결론의 기존 PCIe 데이터 전송량 분석 문구 교체.

## 16. 구현 및 참고 자료

- [Starling 원본 검색 루프 (frontier 선택, 비동기 읽기, remaining, wait, target)](https://github.com/zilliztech/starling/blob/17dc3e8a011533a62374445f53963e951b72883a/src/page_search.cpp#L213-L350)
- [Starling 원본 Linux AIO 제출 및 완료 확인](https://github.com/zilliztech/starling/blob/17dc3e8a011533a62374445f53963e951b72883a/src/linux_aligned_file_reader.cpp#L207-L247)
- [현재 공통 Page Search 루프](https://github.com/ohdh95/page-search/blob/2422e169fafca4dd63d6d0fc8297f07f64f54bc3/src/page_search.cpp#L252-L432)
- [현재 CMM-H 동기/헬퍼 페이지 접근 구현](https://github.com/ohdh95/page-search/blob/2422e169fafca4dd63d6d0fc8297f07f64f54bc3/src/page_access.cpp#L96-L170)
- [실행 모드 및 계측 문서](https://github.com/ohdh95/page-search/blob/2422e169fafca4dd63d6d0fc8297f07f64f54bc3/README.md)
- [장치 실험 및 외부 controller 규약](https://github.com/ohdh95/page-search/blob/2422e169fafca4dd63d6d0fc8297f07f64f54bc3/docs/DEVICE_RUNS.md)
- [호스트 RAM 검증 기록](https://github.com/ohdh95/page-search/blob/2422e169fafca4dd63d6d0fc8297f07f64f54bc3/docs/VALIDATION.md)
- [실험 매트릭스 runner](https://github.com/ohdh95/page-search/blob/2422e169fafca4dd63d6d0fc8297f07f64f54bc3/scripts/run_iv_a.py)
- [결과/overlap/NAND 분석기](https://github.com/ohdh95/page-search/blob/2422e169fafca4dd63d6d0fc8297f07f64f54bc3/scripts/analyze_iv_a.py)
- [기존 구현 계획](https://github.com/ohdh95/page-search/blob/2422e169fafca4dd63d6d0fc8297f07f64f54bc3/docs/IV-A_IMPLEMENTATION_PLAN.md)

이 계획은 위 커밋의 정적 코드 검토와 저장소에 기록된 테스트 결과, 기존 논문의 실험 설정을 토대로 작성했다. 본 문서 작성 과정에서 장치를 실행하거나 새로운 성능 측정을 수행하지 않았다. 실험 반복 횟수, W=1 우선/W=4 추가 및 DEEP 선택 실험은 권장 계획이며 실제 가용 자원과 시간에 따라 조정할 수 있다.
