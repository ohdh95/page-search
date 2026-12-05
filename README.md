# IV-A Page Search: sequential / parallel CMM-H preparation and SSD

[Selective Page Search 사용법](#selective-page-search) · [Deferred Page Search](#deferred-page-search) · [IV-A Selective Page Search 실험 결과](#iv-a-selective-page-search-실험-결과) · [IV-A Deferred Page Search 실험 결과](#iv-a-deferred-page-search-실험-결과)

2026-11-30: **최소 가설 검증 6개 구성 × 10,000쿼리 × 1회**를 새로 실행했습니다.
SSD Sync→Async 지연 28.10% 감소, CMM-H LatePrepare→SyncLoad 0.10% 증가,
ParallelLoad→ParallelPrefetch 31.97% 감소를 관측했습니다. 각 비교에서 결과·검색 작업량·NAND 수는 같습니다.
단일 반복의 예비 결과이며, 상세 trace와 과거 측정값을 사용하지 않았습니다.
[결과·해석·PDF](artifacts/iv-a-pilot-20261130-a1/RESULT.md) ·
[조건·재현·원자료](artifacts/iv-a-pilot-20261130-a1/README.md).

2026-11-30: native NAND 계측·retained-session controller·실제 CPU/PFN 검증·LUN probe·보고서 생성을 추가했습니다.
**Cylon+ 6개 모드와 FEMU SSD 2개 모드의 각 32-query smoke 검증을 완료했습니다.**
Top-K·검색 작업량·Recall 일치, 병렬 모드 NAND 최대 동시성 4, 동일 LUN 직렬화를 확인했습니다.
10,000-query × 3회 본 성능 재실험은 아직 실행하지 않았습니다.
[구현·재현 방법](docs/IV-A_NATIVE_CONTROLLER.md) · [실제 장치 검증 결과](artifacts/iv-a-native-smoke-20261130-a1/RESULT.md) ·
[CMM-H 15회 계획](configs/iv-a-cmmh-w4.example.json) · [SSD 6회 계획](configs/iv-a-ssd-w4.example.json).

앞선 W-helper 구현 자체의 설명과 호스트 검증 이력은 [parallel helpers](docs/IV-A_PARALLEL_HELPERS.md)에 보존합니다.

<!-- iv-a-device-results -->
기존 H0/H1 및 SSD의 BIGANN360M BNF 장치 실험 결과는 [result.md](result.md)에 있습니다. 새 W-helper 모드의 결과와 구분해서 보존합니다.

Starling Page Search의 검색 순서를 공유하는 실험용 구현입니다. 참조 리비전은
`zilliztech/starling@17dc3e8a011533a62374445f53963e951b72883a`입니다.

| 실행 모드 (`--page_mode`) | 준비 동작 | helper 수 | 이전 페이지 계산과 중첩 |
|---|---|---:|---|
| `sync-load` — **PS-Load** | main이 선택된 페이지마다 시작 주소의 1바이트를 순서대로 demand load | 0 | 동기 준비 뒤 계산 |
| `helper-prefetch` — **PS-HelperPrefetch** | persistent helper에 batch 게시, helper가 같은 load 수행 | **1 (W와 무관)** | 계산 뒤 wait |
| `parallel-load` | 각 helper가 서로 다른 페이지의 시작 1바이트 demand load | **W** | 전부 wait 후 계산 |
| `parallel-prefetch` | 각 helper가 서로 다른 페이지의 시작 1바이트 demand load | **W** | 계산 뒤 전부 wait |
| `ssd-async` | 원래의 Linux AIO 4 KiB 읽기 | 0 | 계산 뒤 completion 수집 |
| `ssd-sync` | 동일한 SSD 읽기 | 0 | submit 직후 wait |
| `helper-immediate-wait` | 동일한 helper load | 1 | submit 직후 wait |
| `late-load` | 별도 준비 없음 | 0 | target/remaining의 일반 load |
| `late-prepare` | remaining 뒤 main이 페이지 시작 1바이트 load | 0 | 준비와 remaining은 겹치지 않음 |

네 CMM-H 버전은 하나의 바이너리에서 모드로 선택합니다. 검색 루프를 복제하지 않았습니다.
`page_search_ssd_reference`는 동결한 원본 SSD 소스를 사용하는 별도 실행 파일입니다.
`legacy` 모드는 이전 main + W−1 beam helper 구현의 회귀 검증용입니다. IV-A 실행에는
`--page_mode`를 명시하세요. 이전 실험 결과를 새 모드의 성능 결과로 재사용하지 않습니다.

최초 구현 검증 범위(과거 기록): 호스트 RAM에서 기능·동시성 검증 완료. 당시 실제 CMM-H E0 NAND 검증과
BIGANN360M/DEEP180M 장치 성능 측정은 별도 실행이 필요합니다. [검증 기록](docs/VALIDATION.md).

## 빌드와 테스트

Linux x86-64, C++17, CMake ≥3.16, OpenMP, Boost program_options, Intel MKL
(ILP64, intel_thread, core), libiomp5, libaio, libnuma, tcmalloc, Python 3가 필요합니다.
`-march=native`를 사용하므로 실행할 CPU와 호환되는 환경에서 빌드하세요.

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j4
ctest --test-dir build --output-on-failure

cmake -S . -B build-sanitize -DCMAKE_BUILD_TYPE=Debug -DCMMH_READER_SANITIZERS=ON
cmake --build build-sanitize --target page_access_test -j4
ASAN_OPTIONS=detect_leaks=1 UBSAN_OPTIONS=halt_on_error=1 build-sanitize/page_access_test
```

테스트는 작은 고정 seed fixture를 생성합니다. 원본 SSD의 frontier/remaining/target/Top-K
순서, 비트 단위 거리 결과, 페이지 요청과 작업량을 비교합니다. BIGANN uint8 128차원
256 B/record·16 nodes/page와 DEEP float 96차원 512 B/record·8 nodes/page,
R=31, permutation, 마지막 불완전/singleton 페이지, 거리 동률, 중복 이웃을 포함합니다.
원본 동결 파일의 SHA-256은 `source-provenance.json`에 있으며 테스트가 확인합니다.

## 검색 실행

아래 경로와 CPU/NUMA 번호는 예시입니다. BNF/MARGO partition 인덱스 prefix에는 `_partition.bin`,
`_pq_compressed.bin`, `_pq_pivots.bin` 등이 있어야 합니다. DiskANN 기본 레이아웃은
`--index_layout identity`로 선택하며 partition 파일 없이 사용할 수 있습니다. graph의 첫 4 KiB는 header,
논리 page `pid`의 주소는 `base + (uint64_t(pid)+1)*4096`입니다.
입력은 동일한 Starling BNF 레이아웃과 ground truth를 사용합니다.

```bash
mkdir -p results
export OMP_NUM_THREADS=1 OMP_DYNAMIC=FALSE OMP_WAIT_POLICY=PASSIVE
export MKL_NUM_THREADS=1 MKL_DYNAMIC=FALSE OPENBLAS_NUM_THREADS=1 KMP_BLOCKTIME=0

build/page_search --page_mode sync-load --storage_backend cmmh \
  --cmmh_numa_node 1 --search_first_cpu 0 \
  --data_type uint8 --dist_fn l2 --index_layout partition \
  --index_path_prefix /data/bnf --disk_file_path /data/bnf_disk.index \
  --query_file /data/query.u8bin --gt_file /data/gt.bin \
  -T 1 -W 1 -K 10 -L 300 --use_ratio 1.0 \
  --result_path results/ps-load
```

PS-HelperPrefetch는 `--page_mode helper-prefetch --page_helper_cpu 1`로 바꿉니다.
W=4에서도 helper는 정확히 1개입니다. 새 병렬 모드는 `-W 4 --page_mode parallel-load`
또는 `parallel-prefetch`에 `--page_helper_cpus 1,2,3,4`를 사용합니다. W4는 main 1개와 helper 4개입니다.
SSD는 `--page_mode ssd-async` 또는 `ssd-sync`로
바꾸고 CMM-H NUMA/helper 옵션을 빼고 SSD graph 경로를 지정합니다.
`--ssd_cache_mib`는 별도의 SSD FIFO 캐시 실험용이며 기본값 0입니다.
IV-A 접근 모드는 T=1, L2, mem_L=0, node cache=0, SQ/reorder OFF를 강제하고
기존 `--cmmh_beam_workers` 지정은 거부합니다. CPU를 생략하면 허용된 서로 다른 CPU를
고르지만, 실제 실험에서는 vCPU와 host pCPU 매핑을 명시하고 검증하세요.

호스트 RAM에서도 실행되므로 NUMA 번호만 지정했다고 CMM-H 배치가 증명되지는 않습니다.
초기 staging은 8개 worker로 수행하며 측정 범위에서 제외합니다. device cache/EPT 상태,
PFN residency, Next-N=0, host vCPU pinning은 아래 gate에서 외부 controller로 검증합니다.

### Selective Page Search

Selective Page Search는 Beam Search의 현재 라운드에서 target을 먼저 확장합니다.
각 쿼리에서 target 페이지를 처음 방문했을 때, 같은 페이지의 후보 중 PQ 거리가 가까운
노드를 최대 `--extra_k`개 더 확장합니다. 현재 라운드의 target과 이미 확장한 노드는
후보에서 제외하며, PQ 거리가 같으면 노드 ID 순으로 선택합니다.

`--extra_k` 기본값은 `0`이며, 같은 페이지 접근 정책에서는 Beam Search와 검색 순서와
결과가 같습니다. 상한은 페이지당 레코드 수에서 1을 뺀 값입니다. 예를 들어 한 페이지에
16개 레코드가 들어가는 BIGANN360M 인덱스는 `0`부터 `15`까지 지원합니다.

아래는 CMM-H에서 identity 레이아웃을 검색하는 예시입니다. BNF/MARGO partition 인덱스는
`--index_layout partition`과 해당 인덱스 경로를 지정합니다.

```bash
mkdir -p results
build/page_search --storage_backend cmmh --page_mode late-load \
  --search_mode selective --extra_k 8 --cmmh_numa_node 1 --search_first_cpu 0 \
  --data_type uint8 --dist_fn l2 --index_layout identity \
  --index_path_prefix /data/bigann360m --disk_file_path /data/bigann360m_disk.index \
  --query_file /data/query.u8bin --gt_file /data/gt.bin \
  -T 1 -W 4 -K 10 -L 300 --result_path results/selective-k8
```

SSD에서는 `--storage_backend ssd --page_mode ssd-sync`를 사용하고 `--cmmh_numa_node`를
생략합니다. Beam 비교군은 같은 접근 모드와 입력에서 `--search_mode beam --graph_access_stats`를
사용하며 `--extra_k`를 생략합니다. Original Page Search의 확장 비율은
`--search_mode page --use_ratio 1.0`처럼 지정합니다.

Selective에서는 그래프 접근 계측이 자동으로 켜집니다. `_graph_access.csv`에는 쿼리별
그래프 접근량과 캐시라인 추정치를, trace를 켜면 `_graph_ranges.csv`에 표본 쿼리의 접근 범위를
기록합니다. 계측 실행의 지연에는 계측 비용이 포함되며, 추정 그래프 접근량과 Cylon의 NAND
읽기 카운터는 별도 지표입니다.

### Deferred Page Search

`--search_mode deferred --extra_k 8`은 Beam이 현재 라운드의 target을 모두 확장한 뒤,
처음 만난 페이지마다 미발견 노드를 호스트 PQ 거리와 노드 ID 순서로 정렬합니다.
최대 `extra_k`개의 삽입을 시도하며, 후보 목록이 가득 차면 최악 거리보다 가까운
후보만 받습니다. 삽입한 후보의 벡터와 이웃은 나중에 정규 Beam target으로 선택될 때
읽습니다. `extra_k=0`의 검색 순서와 결과는 Beam과 같습니다.

위 Selective CMM-H 예시에서 검색 모드만 `deferred`로 지정하면 됩니다. SSD에서는
`--storage_backend ssd --page_mode ssd-sync --ssd_cache_mib 0`을 사용합니다.
두 경로에서 L2, raw vector, T=1, H=0, 노드 캐시 0, `mem_L=0`, 무제한 I/O가 필요합니다.
`extra_k` 상한은 페이지당 레코드 수에서 1을 뺀 값입니다. `--use_ratio`는 Original Page Search의 옵션입니다.

Deferred의 메타데이터는 schema version 3이고 `_graph_access.csv`에 페이지 고려,
PQ 순위 계산, 삽입 시도, 거리 거절, 삽입, 확장, 미확장 카운터를 기록합니다.
후속 확장은 일반 target으로 집계합니다. `--search_trace`는 후보 삽입, 거절, 후속
확장 이벤트를 기록하고 `scripts/analyze_selective.py`는 그래프 범위와 함께 검증합니다.
`scripts/make_selective_config.py --deferred-k 0 1 8 15`는 기존 비교군에 Deferred
조건을 추가하며, retained controller와 리포터는 기존 v1과 새 v2 계획을 읽습니다.
[SSD 및 CMM-H 32쿼리 검증 결과](artifacts/iv-a-deferred-smoke-2026-12-03/README.md) ·
[BIGANN360M 세 레이아웃 본 측정](artifacts/iv-a-deferred-2026-12-04/README.md)

### IV-H CMM-H 타이밍 측정

Beam, Deferred 및 H4 Original에 `--timing_only`를 지정하면 query latency, Recall, 검색 작업량,
main/helper CPU 시간을 기록합니다. Graph Payload 계측은 비활성화됩니다. H0는
`--page_mode late-load`, H4는 `-W 4 --page_mode parallel-load --page_helper_cpus 1,2,3,4`로
실행합니다. H4는 라운드별 frontier에서 처음 등장한 순서대로 페이지를 배정해 페이지마다
시작 바이트를 한 번 읽고, 모든 읽기가 완료되면 기존 target 순서대로 확장합니다.
Original은 `--search_mode page --use_ratio 1 --page_mode parallel-load --page_pipeline 0`을
사용하며, 현재 frontier의 읽기가 끝난 뒤 이전 페이지 계산을 시작합니다.

`--iv_h_session_plan`은 `label page_mode W L query_count trace_first trace_count algorithm extra_k sigma accounting`
형식의 세션을 받습니다. `accounting`에 `timing` 또는 H0에서 `graph`를 지정합니다.
Original 행은 `algorithm=page`, `extra_k=0`, `sigma=1`, `parallel-load`, `timing`을 사용합니다.
`--frontier_policy distinct-page`는 `--search_mode deferred --extra_k 15`처럼
추가 후보를 사용하는 CMM-H Deferred에서 지원합니다. 한 빔에서 페이지마다 target을
하나만 선택하며, 건너뛴 같은 페이지의 후보는 이후 빔에서 선택될 수 있습니다.
기본 정책은 `node`입니다. IV-H 계획에는 마지막 열로 `node` 또는 `distinct-page`를
지정할 수 있으며, 생략하면 기존 형식으로 실행됩니다.
`scripts/run_iv_h.py`는 Cylon+에서 같은 layout의 graph와 PQ를 유지한 채 각 측정 구간의
장치 캐시와 카운터를 초기화합니다. `scripts/report_iv_h.py`는 전체 쿼리의 지연과 별도
진단 구간의 NAND 서비스 동시성을 집계합니다.

## 보존한 검색 순서와 메모리

1. 현재 candidate에서 다음 distinct-page frontier를 먼저 확정합니다.
2. 해당 모드로 현재 batch를 준비/게시합니다. `parallel-load`와 immediate-wait 대조군은 여기서 완료를 기다립니다.
3. 이전 batch의 target을 제외한 모든 유효 노드의 exact distance를 계산합니다.
4. 원본처럼 `floor(use_ratio*(page_size-1))`개를 거리·slot 순서로 이웃 확장합니다.
5. 현재 batch 완료를 확인한 뒤 각 페이지의 target 하나를 계산·확장합니다.
6. 원본의 k/nk 갱신·종료·Top-K 정렬을 유지합니다.

`use_ratio=0`도 remaining exact 계산은 수행합니다. `use_ratio=1`도 remaining 정렬을
생략하지 않습니다. 빈 frontier에서 이전 batch는 처리하며, 검색 종료 뒤 마지막 batch를
추가 flush하지 않습니다. 유한 I/O limit의 마지막 batch 초과도 원본과 같고 주 실험은
기본 `UINT32_MAX`를 사용합니다. visited는 PQ 계산 전에 갱신합니다.

새 CMM-H 모드는 query 중 `sector_scratch`와 `last_pages` 모두 **0 B**입니다.
이웃 필터링은 별도 ID scratch에 쓰고 원래 graph는 수정하지 않습니다. SIMD padding이
필요하면 벡터만 scratch로 복사합니다. 초기 header/medoid 읽기는 측정 밖의 복사입니다.
쿼리/PQ/후보/visited/좌표 scratch와 전체 CMM-H backing은 별도로 존재합니다.
SSD의 sector scratch는 thread당 128×4096=512 KiB, last_pages는 2×W×4096 B입니다.
페이지 mapping은 flat node IDs와 64-bit 경계 배열을 써서 페이지별 heap allocation을
없앴습니다. forward+reverse mapping의 실제 capacity bytes를 metadata에 기록합니다.

핵심 코드는 [공통 루프](src/page_search.cpp), [페이지 접근 정책/메일박스](src/page_access.cpp),
[flat mapping](include/page_layout.h), [SSD AIO](src/linux_aligned_file_reader.cpp)입니다.
helper는 검색 자료구조를 만지지 않고 load만 합니다. 단일 in-flight mailbox,
monotonic ticket, mutex/condition_variable을 사용하며 load 중 mutex를 잡지 않습니다.

## 계측과 실험 도구

각 `result_path_L`에 결과 ID/거리 binary, `_queries.csv`, `_metadata.json`을 저장합니다.
`--search_trace --trace_first 0 --trace_count 16`은 지정한 쿼리만 `_trace.csv`로 저장합니다.
성능 반복은 trace OFF, 타임라인 분석은 별도 trace ON 실행으로 구분하세요.

- Query CSV: latency, Recall, target/remaining/expanded/PQ/exact 작업량, 논리 페이지,
  준비·submit/remaining/wait/target 시간, main/helper CPU 시간, 논리 순서 digest.
- Trace: query/round, page/target/slot, thread ID/CPU, submit/load/remaining/wait/target 이벤트.
  worker의 load 이벤트에는 전역 batch ticket이 있고 main 이벤트는 query/round로 연결합니다.
  helper 이벤트는 worker-local vector에 저장했다가 완료 확인 때 병합합니다.
- helper CPU는 query 경계에서 helper thread CPU clock을 읽어 mailbox/wakeup 비용도 포함합니다.
  `helper_cpu_us`는 전체 합, `helper_cpu_per_thread_us`는 affinity 순서의 각 helper 값입니다.
  host QEMU/vCPU/FTL CPU는 포함하지 않으며 controller가 별도 보존해야 합니다.
- `batch_done`은 worker의 load 종료 직후, completion 게시 직전에 기록합니다.
  target 사용 전 완료 확인은 `wait_end`로 확인합니다.

```bash
python3 scripts/analyze_iv_a.py --stem results/helper_300 \
  --compare results/load_300 --output results/helper-summary.json
```

분석기는 Mean/P50/P95/P99, 작업량, CPU, phase 비용과 **load interval 합집합 ∩ remaining**을
계산합니다. 분모 0은 null(N/A)입니다. guest timestamp와 host NAND timestamp의 교집합은
clock 교정을 하지 않았으므로 계산하지 않습니다. 논리 page/touch 수는 NAND count가 아닙니다.
외부 snapshot은 `--nand-before FILE --nand-after FILE`로 별도 결합합니다.
origin이 검증되지 않은 helper/main NAND·re-fetch 값은 null로 남깁니다.

[실험 controller 사용법](docs/DEVICE_RUNS.md), [실행 설정 예시](configs/iv-a.example.json),
[사용자가 제공한 계획](docs/IV-A_IMPLEMENTATION_PLAN.md)을 참고하세요.
이전 도구/모드의 설명은 [LEGACY.md](docs/LEGACY.md)에 보존했습니다.

## IV-A Selective Page Search 실험 결과

2026-12-03 BIGANN360M identity 인덱스로 Cylon CMM-H에서 Beam Search, Original Page Search,
Selective Page Search를 비교했습니다. 장치 용량은 96 GiB, 캐시는 4,915 MiB이며,
10,000개 쿼리를 `T=1`, `W=4`, `K=10`으로 실행했습니다.

- 32-query 스모크 9개와 `L=300` 파일럿 9개 조건을 완료했습니다.
- `L=50, 100, 150, 200, 300, 400`의 스윕 30개 조건을 집계했습니다. VM 재시작 전 24개와
  재시작 후 6개는 각 실행의 출처를 기록합니다.
- 스윕에서 Recall@10 95% 기준으로 고른 대표 조건 5개를 각각 3회 반복했습니다. 조건별
  Recall@10과 Top-K는 파일럿·스윕과 일치했고, NAND 읽기의 최대 차이는 쿼리당 0.0262회였습니다.

| 자료 | 위치 |
|---|---|
| 결과 요약, 집계 CSV, 그래프 | [실험 결과](artifacts/iv-a-selective-2026-12-03/README.md) |
| 실험 방법과 재현 명령 | [실험 방법](docs/iv-a-selective/experiment-method.md) |
| 오류 원인, 해결 절차, 재검증 기록 | [오류 해결 기록](docs/iv-a-selective/troubleshooting.md) |
| 단계별 원본 CSV·Top-K 바이너리·장치 카운터·스모크 trace | [원본 다운로드](https://github.com/ohdh95/page-search/releases/tag/iv-a-selective-2026-12-03) |

같은 BIGANN360M identity 인덱스로 물리 NVMe에서 `σ=0`과 `σ=0.3`을 `ssd-sync`·`ssd-async`로
후속 측정했습니다. [SSD Original Page Search 결과와 원본](artifacts/iv-a-ssd-page-search-2026-12-03/README.md)

`ssd-async`에서 `σ=0.3`과 `σ=1`의 L 스윕을 추가했습니다.
[6개 L의 페이지 요청 수와 원본](artifacts/iv-a-ssd-page-search-2026-12-03/l-sweep/README.md)

## IV-A Deferred Page Search 실험 결과

2026-12-04 BIGANN360M의 DiskANN·Starling·MARGO 레이아웃에서 `L=300`, `W=1/4`, `K=10`,
`T=1`, `H=0`으로 조건당 10,000쿼리를 측정했습니다. 물리 SSD에서는 Beam, Original, Deferred를
36조건에서 비교했고, SSD에서 선정한 대표 조건을 Cylon V2 CMM-H의 18조건에서 확인했습니다.
CMM-H는 레이아웃당 그래프를 한 번 적재했고 조건마다 캐시·EPT와 NAND 카운터를 초기화했습니다.

Starling·MARGO의 대표 Deferred는 CMM-H에서 Beam보다 Recall@10이 0.17~0.26%p 높았고,
모델 NAND 읽기는 쿼리당 2.45~3.38회 적었습니다. 같은 L의 Original σ=0.3과 비교하면
Graph Payload는 약 88% 작았고, Recall@10은 1.24~1.27%p 낮았습니다.

| 자료 | 위치 |
|---|---|
| 전체 요약과 실험 방법 | [Deferred 실험 결과](artifacts/iv-a-deferred-2026-12-04/README.md) |
| 물리 SSD 집계와 그림 | [결과 CSV](artifacts/iv-a-deferred-2026-12-04/ssd/results.csv) · [Graph Payload](artifacts/iv-a-deferred-2026-12-04/ssd/graph-payload.pdf) · [페이지 요청](artifacts/iv-a-deferred-2026-12-04/ssd/page-requests.pdf) |
| CMM-H 집계와 비교 | [결과 CSV](artifacts/iv-a-deferred-2026-12-04/cmmh/results.csv) · [방식별 비교](artifacts/iv-a-deferred-2026-12-04/cmmh/comparison.csv) |
| 원본 CSV·Top-K·트레이스·카운터 | [원본 다운로드](https://github.com/ohdh95/page-search/releases/tag/iv-a-deferred-2026-12-04) |

### CMM-H DiskANN Original σ=1, W=4

[BIGANN360M L sweep 6조건](artifacts/iv-a-cmmh-diskann-original-w4-sigma1-2026-12-04/README.md)에서 결과 표와 원본을 확인할 수 있습니다.

### CMM-H DiskANN Deferred k=8, 15

[W=4, L=300 추가 실험](artifacts/iv-a-cmmh-diskann-deferred-k8-k15-2026-12-04/README.md)에서 신규 결과, 기존 조건 비교 및 원본을 확인할 수 있습니다.

## IV-H Cylon+ 결합 실험

BIGANN360M에서 DiskANN·Starling·MARGO의 Beam과 Deferred(k=1)를 H0/H4로 비교했습니다.
[12조건 1차 측정 결과](artifacts/iv-h-combined-2026-12-05/first-pass/README.md)에
조건별 10,000쿼리의 지연, NAND 읽기 수, Recall@10 및 비교 그림을 정리했습니다.

[Original σ=1과 Deferred k=15 추가 측정](artifacts/iv-h-sigma1-k15-2026-12-05/README.md)은
Starling·MARGO의 신규 4조건과 기존 CMM-H 11조건을 합쳐 NAND 읽기, Graph Payload, Recall@10을 비교합니다.

[H4 검색 방식 비교](artifacts/iv-h-h4-page-search-comparison-2026-12-05/README.md)에는 DiskANN·Starling·MARGO의
Beam, Original σ=1, Deferred k=15 본 측정 9조건과 첫 200쿼리 NAND 서비스 진단이 있습니다.

[Selective-DP 비교](artifacts/iv-h-selective-distinct-page-2026-12-05/README.md)에는 세 레이아웃의
H4 본 측정 12조건, H0 Graph Payload 계측 및 NAND 준비 배치 진단이 있습니다.
