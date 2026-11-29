# IV-A. CMM-H 기반 Page Search 구현 및 실험 계획

- **목적:** Starling의 Page Search에서 사용하는 비동기 I/O–연산 파이프라인을 CMM-H 환경에 적용하고, 일반적인 동기식 load 기반 접근과 헬퍼 스레드 기반의 비동기 선행 읽기를 비교한다.
- **구현 대상:** 현재 연구의 CMM-H 기반 ANNS 코드 및 Cylon/Cylon+ 실험 환경. 기존 DiskANN Beam Search 구현은 변경하지 않고 별도 Page Search 경로를 추가한다.
- **참조 소스:** [zilliztech/starling](https://github.com/zilliztech/starling), 확인한 리비전 `17dc3e8a011533a62374445f53963e951b72883a`.
- **문서 상태:** 구현 지시서 및 실험 설계. Starling 공개 코드를 확인했으며, 연구자의 로컬 ANNS/Cylon+ 코드 자체는 확인하거나 수정하지 않았다. 아래 새 함수명·CLI·로그 형식은 구현 제안이며 기존 코드에 실제 존재한다고 가정하지 않는다. 결과 수치는 아직 측정되지 않았다.

---

## 1. 연구 목표와 비교 범위

기존 SSD 기반 Page Search는 비동기 I/O를 통해 새로운 탐색 대상 페이지를 요청한 뒤 이전 라운드에서 가져온 페이지의 나머지 노드를 처리하고, 이후 I/O 완료를 확인한다. CMM-H는 load/store 기반 접근을 제공하지만, 이 요청 발행과 완료 대기 구간을 동일하게 표현하는 비동기 I/O 인터페이스가 일반 demand load에 내재되어 있지는 않다. 특히 NAND 캐시 미스가 발생하면 데이터에 의존하는 연산이 읽기 완료까지 기다린다. 현재 Cylon의 동기식 EPT fault 경로에서는 해당 vCPU의 게스트 실행 자체가 멈추므로 이 차이가 명확하게 드러난다.

실제 CPU는 비순차 실행을 통해 독립적인 load와 연산을 일부 중첩할 수 있다. 따라서 본 절의 주장은 “CMM-H에서 load와 연산의 중첩이 원천적으로 불가능하다”가 아니라 “기존 SSD의 명시적인 비동기 I/O 파이프라인을 동기식 load로 단순 대체하면 소프트웨어가 제어하는 읽기–연산 중첩이 유지되지 않을 수 있다”로 한정한다.

비교 대상은 아래 두 가지이며, **검색 알고리즘, 데이터 배치, 다음 페이지 선택 시점, 연산 순서와 탐색 종료 조건은 동일하게 유지**한다.

| 항목 | PS-Load (필수) | PS-HelperPrefetch (필수) |
|---|---|---|
| Page Search | 동일 | 동일 |
| 다음 페이지 선정 | 라운드 시작 시 | 라운드 시작 시 |
| 읽기 발행 | 검색 스레드의 동기식 demand load | 별도 헬퍼에 작업을 전달하여 비동기 실행 |
| 이전 페이지의 나머지 노드 | 읽기 완료 후 처리 | 헬퍼가 읽는 동안 처리 |
| 다음 페이지 사용 직전 | 추가 대기 없음(일반 load 미스 가능) | 헬퍼 완료 확인 후 사용(일반 load 미스 가능) |
| 검색 연산 담당 | 검색 스레드 1개 | 검색 스레드 1개 |
| 헬퍼 | 없음 | 고정된 헬퍼 1개 |
| Next-N prefetch | OFF | OFF |
| 인덱스 | 동일 Starling BNF 레이아웃 | 동일 Starling BNF 레이아웃 |

PS-Load의 준비 load는 비동기 prefetch가 아니다. 원본의 `submit_reqs()` 위치에서 실제 페이지를 동기적으로 접근하여 준비하는 기준선이다. 추가로 **실제 사용 직전에 처음 load를 하는 PS-LateLoad**를 검증 조건으로 권장한다. PS-LateLoad는 조기 동기식 준비의 순서 선택이 기준선에 미치는 영향을 확인하기 위한 것이며 필수 두 모드를 대체하지 않는다.

현재 사용하는 Cylon 구현에는 호출 가능한 주소 지정형 SW prefetch가 구현되어 있지 않다는 연구자의 확인을 전제로 한다. 따라서 헬퍼 스레드로 **SW prefetch의 비동기적 데이터 준비 동작을 모사**한다. Cylon 전체 또는 모든 버전이 이를 지원하지 않는다고 일반화하지 않는다. 실제 CMM-H prefetch API(예: CXL.io 기반 명시적 캐시 제어)와 헬퍼의 CPU demand load는 제어 경로, CPU 자원 사용, 캐시라인 전송, 요청/완료 비용이 서로 다르므로 실제 장치 명령의 성능을 재현했다고 주장하지 않는다.

기존 IV-F절은 여러 NAND 읽기 간의 중첩(읽기–읽기)을 평가한다. 새 IV-A절은 NAND 읽기와 검색 연산 사이의 중첩(읽기–연산)을 평가한다. IV-G절의 Next-N 방식은 요청 페이지에 인접한 논리 페이지를 추가로 읽는 반면, 새 실험은 Page Search가 이미 선정한 실제 frontier 페이지를 준비한다.

## 2. Starling 원본 코드 분석

### 2.1 반드시 참조해야 할 파일

아래 링크는 확인한 리비전으로 고정하였다.

| 파일 및 줄 | 확인된 역할 |
|---|---|
| [`src/page_search.cpp` L10–36](https://github.com/zilliztech/starling/blob/17dc3e8a011533a62374445f53963e951b72883a/src/page_search.cpp#L10-L36) | `_partition.bin`의 페이지별 노드 순서(`gp_layout_`)와 노드→페이지 매핑(`id2page_`) 로드 |
| [`src/page_search.cpp` L39–192](https://github.com/zilliztech/starling/blob/17dc3e8a011533a62374445f53963e951b72883a/src/page_search.cpp#L39-L192) | `PQFlashIndex<T>::page_search()`: 쿼리 초기화, PQ 거리, 정확 거리, 이웃 확장, 시작 후보 구성 |
| [`src/page_search.cpp` L194–275](https://github.com/zilliztech/starling/blob/17dc3e8a011533a62374445f53963e951b72883a/src/page_search.cpp#L194-L275) | frontier 선택, `page_visited`, `AlignedRead` 생성, 비동기 읽기 발행 |
| [`src/page_search.cpp` L277–325](https://github.com/zilliztech/starling/blob/17dc3e8a011533a62374445f53963e951b72883a/src/page_search.cpp#L277-L325) | 이전 라운드의 나머지 노드 처리, 호스트 캐시 노드 처리, I/O 완료 대기 |
| [`src/page_search.cpp` L327–390](https://github.com/zilliztech/starling/blob/17dc3e8a011533a62374445f53963e951b72883a/src/page_search.cpp#L327-L390) | 현재 frontier의 목표 노드 처리, 이전 페이지 버퍼 갱신, 다음 라운드 및 Top-K 반환 |
| [`src/linux_aligned_file_reader.cpp` L207–247](https://github.com/zilliztech/starling/blob/17dc3e8a011533a62374445f53963e951b72883a/src/linux_aligned_file_reader.cpp#L207-L247) | `submit_reqs()` 내부 `io_prep_pread()`/`io_submit()`, `get_events()` 내부 `io_getevents()` |
| [`include/pq_flash_index.h` L35–58](https://github.com/zilliztech/starling/blob/17dc3e8a011533a62374445f53963e951b72883a/include/pq_flash_index.h#L35-L58), [L138–145](https://github.com/zilliztech/starling/blob/17dc3e8a011533a62374445f53963e951b72883a/include/pq_flash_index.h#L138-L145), [L273–276](https://github.com/zilliztech/starling/blob/17dc3e8a011533a62374445f53963e951b72883a/include/pq_flash_index.h#L273-L276) | scratch, `page_visited`, Page Search 인터페이스 및 페이지 매핑 |
| [`tests/utils/index_relayout.cpp` L77–145](https://github.com/zilliztech/starling/blob/17dc3e8a011533a62374445f53963e951b72883a/tests/utils/index_relayout.cpp#L77-L145) | 페이지별 노드 순서대로 레코드를 재배치하고 페이지 단위로 기록 |
| [`tests/search_disk_index.cpp` L117–144](https://github.com/zilliztech/starling/blob/17dc3e8a011533a62374445f53963e951b72883a/tests/search_disk_index.cpp#L117-L144), [L245–276](https://github.com/zilliztech/starling/blob/17dc3e8a011533a62374445f53963e951b72883a/tests/search_disk_index.cpp#L245-L276), [L385–412](https://github.com/zilliztech/starling/blob/17dc3e8a011533a62374445f53963e951b72883a/tests/search_disk_index.cpp#L385-L412) | 실행 경로, `beamwidth`, `mem_L`, `num_nodes_to_cache`, `use_ratio`, `search_io_limit` 설정 |

이번 구현은 일반 `page_search()`를 기준으로 한다. `page_search_interim()`(persistent/range-search용 변형)이나 `page_search_sq()`(scalar quantization)는 사용하지 않는다.

### 2.2 자료구조와 변수의 역할

| 원본 변수 | 역할 | CMM-H 구현 |
|---|---|---|
| `retset`, `cur_list_size` | PQ 거리 기준 최대 L개 후보, 각 후보의 확장 여부 flag | 기존 후보 자료구조 및 삽입 규칙 재사용 또는 동일하게 이식 |
| `visited` | 이미 후보 발견/등록 처리한 노드 ID 집합 | 유지. 정확 거리 계산 여부와는 별도 개념 |
| `page_visited` | 이번 쿼리에서 읽기 대상으로 선택한 페이지 ID 집합 | 유지. 장치 캐시 상주 상태나 쿼리 간 캐시와 무관 |
| `id2page_` | 노드 ID → 페이지 ID | 기존 node offset 매핑에서 구성 가능 |
| `gp_layout_` | 페이지 → 실제 슬롯 순서의 노드 ID 목록 | 기존 레이아웃에서 역매핑 생성 |
| `frontier` | 현재 라운드에서 선택된 목표 노드 ID 목록 | `PageTask{page_id, target_id, target_slot}`로 표현 |
| `frontier_read_reqs` | 현재 라운드의 비동기 SSD 읽기 요청 | PageTask batch 및 읽기 backend로 대체 |
| `sector_scratch` | 현재 라운드의 SSD 읽기 결과 버퍼 | 기본 direct-access 모드에서 제거, 필요 시 스냅샷 모드에만 사용 |
| `frontier_nhoods` | 목표 노드 ID와 읽은 sector buffer 주소의 쌍 | 현재 batch의 페이지/목표 노드 메타데이터 |
| `last_io_ids`, `last_pages` | 이전 라운드 목표 노드 ID와 복사해 둔 페이지 데이터 | 기본 direct-access 모드에서 `prev_batch` 메타데이터로 대체 |
| `full_retset` | 정확 거리를 계산한 결과 목록 | 유지 |
| `k`, `nk` | 후보 탐색 위치와 가장 앞쪽에 새로 삽입된 후보 위치 | 원본의 갱신 규칙 유지 |
| `use_ratio` | 페이지의 나머지 노드 중 이웃 확장까지 수행할 비율 | 우선 1.0. 두 버전 동일 |
| `nhood_cache`, `coord_cache` | 별도로 구축한 호스트 노드 캐시 | IV-A에서 비활성화하여 장치 캐시의 효과와 혼동 방지 |

`sector_scratch`는 현재 라운드 I/O 목적지이며, 매 라운드 `sector_scratch_idx=0`으로 재사용된다. `last_pages`는 현재 라운드 페이지를 복사하여 다음 라운드에서 나머지 노드를 처리할 때까지 보존하는 버퍼다. 둘 다 장기적인 페이지 캐시가 아니다. 원본 Page Search의 파이프라인은 `last_pages`가 있기 때문에 새 I/O와 이전 페이지의 연산을 독립적으로 실행할 수 있다.

### 2.3 원본 Page Search의 정확한 실행 순서

원본에서는 “현재 페이지의 나머지 노드까지 모두 처리한 후 다음 페이지 선정”이 아니다. **다음 frontier를 먼저 선택하고 읽기를 제출한 뒤 이전 페이지의 나머지 노드를 처리한다.** 따라서 이전 페이지의 나머지 노드가 이번 라운드에 후보 목록을 변경해도 이미 확정된 frontier는 다시 선택하지 않는다.

1. 쿼리 PQ lookup table을 만들고, medoid(또는 optional in-memory navigation graph)로 후보를 초기화한다. 이번 실험에서는 `mem_L=0`으로 medoid 사용.
2. `k`부터 후보를 순회하면서 `flag=true`이고 페이지가 `page_visited`에 없는 노드를 최대 W개 선택한다. 페이지 ID 중복을 제거하고, 선택한 페이지를 즉시 `page_visited`에 삽입하며 목표 노드 flag를 false로 바꾼다. 원본의 `num_seen` 및 cached-node 분기는 호스트 노드 캐시를 사용하지 않으므로 단순화할 수 있다.
3. 선택된 각 페이지에 대해 4 KiB SSD 요청을 만들고 `reader->submit_reqs()`를 호출한다. Starling의 파일에는 metadata sector가 있으므로 주소는 `(pid+1)*SECTOR_LEN`이다. CMM-H 매핑에서 +1을 자동으로 적용하면 안 된다.
4. 이전 라운드의 `last_io_ids` / `last_pages`를 순회한다. 목표 노드는 이미 처리했으므로 제외한다. 같은 페이지의 다른 모든 노드에 대해 원본 벡터와 쿼리의 정확 거리를 계산하고 `full_retset`에 추가한다.
5. 나머지 노드 중 `floor(use_ratio * (p_size - 1))`개를 선택하여 이웃을 확인한다. 선택 수가 양수이고 `vis_size != p_size`이면 원본과 같이 정확 거리로 정렬한 뒤 가장 가까운 노드부터 이웃 확장한다. 일반적으로 `vis_size<=p_size-1`이므로 `use_ratio=1.0`이어도 나머지 노드를 거리 순으로 정렬한다. 이 순서를 생략하면 탐색 경로가 달라질 수 있다.
6. 호스트 캐시 노드를 처리한다(본 실험에서는 비활성화).
7. `reader->get_events(ctx,n_ops)`로 현재 라운드 I/O 완료를 기다린다.
8. 읽은 현재 페이지마다 목표 노드 하나만 정확 거리 계산 및 이웃 확장한다. 페이지를 `last_pages`에 복사하고 목표 ID를 기록하여 다음 라운드에 나머지 노드를 처리할 수 있도록 한다.
9. `k = nk` if `nk<=k`, else `++k`로 후보 탐색 위치를 갱신한다. `k < cur_list_size && num_ios < io_limit` 동안 반복한다.
10. `full_retset`을 정확 거리 기준으로 정렬하고 원본과 동일한 중복 처리 및 Top-K 반환을 수행한다.

원본은 frontier 선택에서 `num_ios`를 라운드 단위로 검사하므로 유한한 I/O limit에 대해 마지막 batch가 limit를 초과할 수 있다. IV-A는 limit을 사실상 무제한으로 두어 이 문제를 제외한다. 원본은 마지막 while 반복 종료 후 `last_pages`를 별도로 flush하지 않고 바로 결과를 정렬한다. 원본 동작을 재현하려면 기본 모드에서 이를 유지해야 한다. 마지막 페이지의 나머지 노드를 별도로 처리하도록 개선한다면 두 CMM-H 모드와 비교하는 SSD 코드에도 동일한 변경을 적용하고 별도의 변형으로 기록한다.

```text
라운드 r-1 끝: P1의 target 처리 → P1 나머지 노드는 보류
라운드 r 시작: retset에서 P2의 target 선정 → P2 읽기 발행
              P1의 나머지 노드 exact distance + 선택된 이웃 확장
              P2 읽기 완료 대기
라운드 r 끝:  P2의 target 처리 → P2 나머지 노드는 보류
```

이는 `W>1`에서도 페이지 하나가 아니라 최대 W개 페이지 batch 단위로 동일하게 진행된다.

## 3. 기존 CMM-H 인덱스 재사용 및 페이지 매핑

### 3.1 데이터 배치

기존 수정본의 설정을 재사용한다. 새로운 그래프나 PQ 코드를 구축할 필요는 없다. 단, 기존 Starling BNF 레이아웃에서 **페이지 안의 실제 레코드 순서**를 복원할 수 있어야 한다.

| 데이터 | 저장 위치 | BIGANN360M | DEEP180M(추가 검증) |
|---|---|---:|---:|
| 원본 벡터 + 이웃 수 + 최대 31개 이웃 ID | CMM-H | 256 B/record | 512 B/record |
| 4 KiB 페이지당 레코드 | CMM-H | 16 | 8 |
| 원본 벡터 크기 | CMM-H | 128 B (`uint8[128]`) | 384 B (`float[96]`) |
| 이웃 정보 크기 | CMM-H | 128 B | 128 B |
| PQ 코드 | 일반 DRAM | 32 B/node | 32 B/node |
| ID→offset / 페이지→ID 매핑 | 일반 DRAM | 64-bit offset 및 32-bit ID 권장 | 동일 |
| retset, visited, page_visited, scratch, helper queue | 일반 DRAM | 기존 자료구조 재사용 | 동일 |

92.16 GB 인덱스를 대상으로 32-bit byte offset을 사용하면 overflow한다. 파일/장치 offset, 페이지 주소 산술에 64-bit 타입을 사용한다. `pid` 자체는 이 크기에서 32-bit로 표현 가능하지만 곱셈 전에 64-bit로 확장한다.

### 3.2 페이지별 노드 매핑 생성

기존 매핑이 원본 node ID별 실제 byte offset이라고 가정한 예시다. 인덱스 시작 주소 및 metadata/header offset을 로컬 코드에서 먼저 확인할 것.

```cpp
// 의사 코드. index_data_base는 실제 첫 데이터 페이지의 주소.
constexpr uint64_t PAGE_BYTES = 4096;
const uint64_t record_bytes = 256; // BIGANN, DEEP은 512
const uint64_t slots = PAGE_BYTES / record_bytes;

// page_to_ids[pid * slots + slot]: 실제 물리 슬롯의 node ID
std::vector<uint32_t> page_to_ids(num_pages * slots, INVALID_NODE);
std::vector<uint32_t> page_count(num_pages, 0);

for (uint64_t id = 0; id < num_nodes; ++id) {
    uint64_t off = data_relative_offset(id); // header는 여기서 한 번만 제외
    uint64_t pid = off / PAGE_BYTES;
    uint64_t in_page = off % PAGE_BYTES;
    assert(pid < num_pages && in_page % record_bytes == 0);
    uint64_t slot = in_page / record_bytes;
    assert(slot < slots && in_page + record_bytes <= PAGE_BYTES);
    assert(page_to_ids[pid * slots + slot] == INVALID_NODE);
    page_to_ids[pid * slots + slot] = static_cast<uint32_t>(id);
    ++page_count[pid];
}
```

- 전체 ID가 정확히 한 번 존재하는지 검사한다. padding 슬롯은 INVALID_NODE로 표시하고 거리 계산 대상에서 제외한다.
- `page_count`만으로 첫 N개 슬롯이 유효하다고 가정하지 말고, contiguous packing을 검사하거나 유효 슬롯을 직접 순회한다.
- 기존 레이아웃 생성 과정이 `_partition.bin`과 같은 목록을 제공한다면 동일한 매핑을 그대로 읽어도 된다. Starling의 `vector<vector<unsigned>>`를 그대로 쓰면 페이지 수만큼 객체/동적 할당 오버헤드가 커지므로 flat array를 권장한다. BIGANN의 역매핑 ID만 약 1.44 GB(360M × 4 B, padding 제외)이며 호스트 DRAM 사용량을 기록한다. 기존 매핑을 중복 생성하지 말고 가능하면 필요한 정보만 유지한다.
- CMM-H 영역은 읽기 전용 논리 인덱스로 취급한다. 메타데이터를 검색 중에 업데이트하지 않는다.

```cpp
struct PageTask {
    uint64_t page_id;
    uint32_t target_id;
    uint32_t target_slot;
};

const std::byte* page_addr(uint64_t pid) {
    return index_data_base + pid * uint64_t{4096};
}
const std::byte* node_addr(const PageTask& task) {
    return page_addr(task.page_id) + uint64_t(task.target_slot) * record_bytes;
}
```

실제 Cylon+의 LPN은 에뮬레이션 영역의 시작 위치 기준일 수 있다. ANNS 내부 `page_id`와 장치 LPN을 별도로 기록하고, base offset을 반영해 일치 여부를 검증한다. `page_id == LPN`을 검증 없이 가정하지 않는다.

## 4. 공통 검색 연산 구현: 원본과 동일하게 유지할 부분

### 4.1 CMM-H 인덱스를 수정하지 않도록 주의

Starling 원본 `compute_and_push_nbrs()`(L141–170)는 읽어온 node buffer의 이웃 ID 배열을 직접 덮어쓰며 아직 방문하지 않은 이웃만 배열 앞쪽으로 압축한다. SSD scratch는 임시 버퍼이므로 가능하지만, CMM-H 레코드에 이 로직을 그대로 적용하면 **실제 그래프가 변형**된다. 여러 쿼리의 정확도, 읽기 횟수, 실험 재현성이 모두 깨질 수 있다.

CMM-H 버전에서는 이웃 수와 ID를 const 포인터 또는 `memcpy`로 읽고, 방문하지 않은 이웃은 일반 DRAM의 로컬 scratch에 별도로 저장한다. 정확 거리 계산에 필요한 좌표 scratch도 기존 SIMD 정렬 요건을 준수한다.

```cpp
// 개념 코드: read_u32는 alignment/aliasing 안전한 memcpy 기반 함수.
// pq_dist_batch(), insert_into_pool()는 기존 코드 또는 Starling 규칙을 이식.
void expand_neighbors(const std::byte* record, SearchState& s, unsigned& nk) {
    const uint32_t n = read_u32(record + vector_bytes);
    assert(n <= R);
    uint32_t ids[31]; // R=31 고정 실험; 일반화 시 크기 검증
    unsigned count = 0;
    for (unsigned j = 0; j < n; ++j) {
        const auto id = read_u32(record + vector_bytes + 4 + 4*j);
        assert(id < num_nodes);
        if (s.visited.insert(id).second) ids[count++] = id;
    }
    if (count == 0) return;
    float dists[31];
    pq_dist_batch(ids, count, s.pq_table, dists);
    s.pq_distance_count += count;
    for (unsigned j = 0; j < count; ++j) {
        // 원본과 동일한 full-list pruning 및 InsertIntoPool의 tie 처리.
        auto pos = insert_into_pool_if_eligible(s, ids[j], dists[j]);
        if (pos) nk = std::min(nk, *pos);
    }
}
```

`visited` 삽입은 원본처럼 PQ 계산/후보 pruning보다 앞에서 실행한다. PQ 거리가 멀어 후보 목록에 들어가지 못한 ID도 이미 발견한 ID로 처리된다. 노드 ID와 페이지 ID 방문 집합은 서로 대체할 수 없다.

### 4.2 목표 노드 처리와 나머지 노드 처리 분리

```cpp
void process_target(const PageTask& p, SearchState& s, unsigned& nk) {
    auto* record = node_addr(p);
    const float dist = exact_distance(record, s.query);
    s.full_retset.push_back({p.target_id, dist});
    ++s.exact_distance_count;
    expand_neighbors(record, s, nk);
}

void process_remaining(const PageTask& p, SearchState& s, unsigned& nk) {
    // 정렬 시 원본과 같은 동률 처리. 서로 다른 페이지의 raw pointer를
    // tie-break로 사용하지 말고 같은 페이지 내 slot 순서와 대응시킨다.
    std::vector<RemainingCandidate> candidates;
    for (auto slot : valid_slots(p.page_id)) {
        auto id = node_id_at(p.page_id, slot);
        if (id == p.target_id) continue;
        const auto* record = page_addr(p.page_id) + uint64_t(slot)*record_bytes;
        float dist = exact_distance(record, s.query);
        ++s.exact_distance_count;
        s.full_retset.push_back({id, dist});
        candidates.push_back({dist, slot});
    }
    const unsigned p_size = valid_node_count(p.page_id);
    const unsigned vis_size = static_cast<unsigned>(use_ratio * (p_size - 1));
    if (vis_size && vis_size != p_size)
        sort_like_starling(candidates); // distance, 이어서 slot (원본 page 내 pointer 순서)
    for (unsigned j = 0; j < vis_size; ++j) {
        auto* record = page_addr(p.page_id) + uint64_t(candidates[j].slot)*record_bytes;
        expand_neighbors(record, s, nk);
    }
}
```

- `use_ratio=0`이어도 나머지 노드의 정확 거리 계산 및 `full_retset` 등록은 수행한다. 이웃 확장만 0개가 된다.
- 동일 페이지의 목표 노드는 나머지 노드 처리에서 제외한다. 두 번 처리하지 않는다.
- 원본은 `last_io_ids` 순서대로 각 페이지를 끝까지 처리한다. W>1에서 페이지 및 노드 처리 순서를 유지한다.
- 현재 batch의 target 처리와 이전 batch의 remaining 처리 사이에서 새로 후보를 선택하지 않는다.
- 같은 페이지의 거리 동률 정렬은 원본 `pair<float,const char*>`와 대응되도록 slot을 사용한다. 최종 후보 정렬 및 중복 제거도 동일하게 유지하고 동률 처리 검증을 수행한다.

### 4.3 frontier 선택

```cpp
Batch choose_frontier(SearchState& s, unsigned W) {
    Batch batch;
    batch.reserve(W);
    unsigned marker = s.k;
    while (marker < s.cur_list_size && batch.size() < W) {
        auto& cand = s.retset[marker];
        uint64_t pid = page_id_of(cand.id);
        if (cand.flag && !s.page_visited.contains(pid)) {
            batch.push_back({pid, cand.id, slot_of(cand.id)});
            s.page_visited.insert(pid);
            cand.flag = false;
        }
        ++marker;
    }
    return batch;
}
```

`page_visited`는 요청 준비 또는 논리 페이지 선택 상태를 나타내며, 헬퍼가 성공적으로 읽었는지 나타내는 것이 아니다. 실제 읽기 완료 여부는 별도의 ticket/state로 관리한다. 원본과 마찬가지로 이미 방문한 페이지의 후보 flag를 무조건 변경하지 않는다. 매 쿼리 시작 시 `visited`와 `page_visited`는 초기화하되 장치 캐시는 기본 연속 쿼리 실험에서 초기화하지 않는다.

## 5. 페이지 데이터 준비 방식 결정

### 5.1 주 실험: CMM-H direct access + 페이지당 한 캐시라인 touch

IV-A의 목적은 SSD와 달리 호스트가 CMM-H 주소에서 직접 데이터를 사용하는 조건에서 선행 읽기가 읽기–연산 중첩을 제공하는지 확인하는 것이다. 따라서 기본 구현에서는 SSD용 4 KiB `sector_scratch`/`last_pages` 복사를 제거하고 페이지와 노드에 직접 접근한다. 두 버전 모두 동일하게 페이지당 하나의 cache-line load로 장치 캐시를 준비하고 실제 노드 연산 시 레코드를 읽는다.

현재 Cylon은 장치 캐시 미스 시 EPT trap으로 해당 NAND 페이지의 지연을 모사하고 페이지 단위로 EPT 접근을 허용한다. 따라서 하나의 cache-line load가 한 NAND 페이지의 읽기를 유발할 수 있다는 점을 마이크로벤치마크로 먼저 검증한다. 한 번의 load로 CPU 캐시에 페이지 전체가 들어온다는 뜻은 아니다. 이후 레코드에 대한 실제 load는 필요하다.

```cpp
// 예시: 실제 컴파일 결과에 load 명령이 남아야 함.
// 4 KiB 정렬된 page 시작의 첫 바이트를 읽음.
inline void touch_page(const std::byte* p) noexcept {
    const auto* v = reinterpret_cast<const volatile unsigned char*>(p);
    unsigned char x = *v;
    (void)x;
}

void prepare_batch(const Batch& batch) {
    for (const auto& p : batch) touch_page(page_addr(p.page_id));
}
```

페이지 준비 구현에서는 `__builtin_prefetch()`/`_mm_prefetch()`를 사용하지 않는다. CPU 캐시 prefetch 힌트이며, Cylon의 EPT fault와 장치 캐시 적재를 반드시 발생시키거나 완료를 보장한다고 볼 수 없다. 실제 demand load를 발행해야 한다. 최적화 빌드의 disassembly로 load가 제거되지 않았는지 확인한다. 일반 DRAM에서 준비한 page ID를 헬퍼에 전달하고 CMM-H 영역을 일반 DRAM으로 복사해 주는 것은 아니다.

정확한 장치 캐시 모사에 대한 한계: 헬퍼 load는 해당 cache line을 헬퍼 CPU 캐시에 넣을 수 있다. 실제 CXL.io 기반 prefetch와 다르므로 본문에 명시한다. touch 주소가 target record와 겹치지 않는 경우/겹치는 경우에 CPU 캐시의 영향이 달라질 수 있다. 두 모드에서 동일한 touch 주소를 사용하며, 필요 시 cache-line 선택을 바꾼 민감도 실험을 수행한다. 매 반복의 `clflush` 등은 기본 검색 실험에 인위적인 비용을 추가하므로 피하고, 마이크로벤치마크에서만 별도로 사용한다.

### 5.2 direct-access와 원본 SSD의 의미 차이

SSD 원본은 읽은 4 KiB를 `last_pages`에 보관하므로 현재 읽기와 겹치는 이전 페이지의 연산에 SSD 재접근이 필요하지 않다. direct CMM-H 버전에서는 이전 페이지의 주소만 저장하므로 다음 batch가 이전 페이지를 장치 캐시에서 축출하면 remaining 연산에서 추가 NAND miss가 발생할 수 있다. 호스트 CPU 캐시와 장치 캐시의 상태 역시 다를 수 있다. 따라서 direct-access 경로는 SSD 원본과 **논리 검색 규칙은 동일하지만 물리적 데이터 보존 방식은 다르다**고 명시한다.

이를 통제하기 위해 다음을 검증한다.

- 이전 라운드에서 이미 준비한 페이지에 remaining 처리 중 추가 NAND 읽기가 발생하는지 추적한다.
- 같은 쿼리 및 모드에서 재읽기/축출 횟수와 전체 NAND 읽기 수를 확인한다. 같을 것이라고 전제하지 않는다.
- Cylon+에서 같은 페이지에 대한 동시 접근이 안전하게 coalesce/serialize되는지 확인한다. W=1이고 서로 다른 prev/curr 페이지여도 캐시 set 충돌 또는 이전 페이지의 EPT miss가 가능하다.
- 필요하면 아래 snapshot 대조 실험을 추가한다. 두 모드 사이에서 direct와 snapshot을 섞지 않는다.

### 5.3 선택적 대조 실험: 원본의 snapshot 방식 유지

원본 Starling의 데이터 보존 방식을 엄밀하게 재현해야 하는 경우 current/prev용 두 개의 일반 DRAM page buffer를 유지한다. 동일한 4 KiB를 양쪽 모드에서 각각 `memcpy`로 준비한다. PS-Load는 검색 스레드가 복사하고, PS-HelperPrefetch는 헬퍼가 복사한다. 이전 페이지 연산은 prev snapshot을 사용하고 current 복사 완료 후 target 처리, swap으로 다음 라운드에 넘긴다.

이 구성은 원본과 대응시키기 쉽고 previous page 재읽기를 배제할 수 있으나, CMM-H의 일반적인 직접 접근 대신 호스트 버퍼 복사를 도입하고 헬퍼가 복사 연산까지 수행한다. 따라서 주 실험과 구별해 **PS-Snapshot-Sync / PS-Snapshot-Async** 등으로 표시한다. helper 방식에서 snapshot의 speedup을 실제 장치 캐시 prefetch의 성능이라고 해석하지 않는다. snapshot을 사용한다면 buffer 2개 각각 `W*4096` 이상 크기, 페이지별 슬롯 인덱스, 완료 동기화 이후에만 버퍼 소비를 보장한다. SSD 원본의 `sector_scratch`와 `last_pages`는 구분되어 있으므로 같은 버퍼를 일찍 덮어쓰면 안 된다.

## 6. 버전 1 — SW prefetch 미사용 (PS-Load)

### 6.1 구현 절차

Starling `src/page_search.cpp`의 I/O 발행 위치(L247–275)에서 `reader->submit_reqs()` 대신 검색 스레드가 `prepare_batch()`를 동기적으로 수행하도록 한다. 이 호출이 완료되기 전에는 이전 라운드의 나머지 노드를 처리하지 않는다. L322–325의 `get_events()`는 이미 준비가 완료되었으므로 별도 호출 없이 진행한다. L327–343의 현재 목표 노드 처리는 직접 주소를 참조한다.

```cpp
while (s.k < s.cur_list_size && s.num_pages_selected < io_limit) {
    unsigned nk = s.cur_list_size;
    Batch curr = choose_frontier(s, W);
    s.num_pages_selected += curr.size();

    // 원본의 submit 지점. 일반 demand load이므로 동기적으로 기다림.
    prepare_batch(curr);

    // 원본 last_pages의 remaining 단계와 동일한 논리 순서.
    for (const auto& p : prev) process_remaining(p, s, nk);
    prev.clear();

    // 호스트 노드 캐시 비활성화. 별도 get_events 없음.
    for (const auto& p : curr) process_target(p, s, nk);

    prev = std::move(curr);
    s.k = (nk <= s.k) ? nk : s.k + 1;
}
return finish_topk_like_starling(s);
```

이것은 “일찍 읽되 동기식으로 완료를 기다리는” 비교 기준이다. `prepare_batch()` 이후 연산을 시작하는 동안 읽기 대기를 숨기지 못한다. Cylon+의 동기 fault 경로에서는 그 차이를 명확히 관측할 수 있다. 직접 사용 시점의 일반 load 자체에서도 추가 미스가 발생할 수 있다.

### 6.2 타임라인

```text
                     다음 페이지 P2 NAND 읽기              
NAND              |=========== P2 ===========|                 
Search thread     | 준비 load / stall        | P1 remaining | P2 target |
                   ^ frontier 결정            ^ 읽기 완료
```

`W>1`에서는 준비 단계에서 W개 페이지를 같은 순서로 순차 touch한다. 기존 Beam Search 헬퍼를 사용해 읽기를 병렬화하지 않는다.

## 7. 버전 2 — 헬퍼 스레드 기반 SW prefetch 모사 (PS-HelperPrefetch)

### 7.1 구현 절차

Starling `submit_reqs()`의 역할을 헬퍼에게 batch를 비동기로 전달하는 함수로 대체한다. `get_events()`의 역할은 해당 batch 완료를 확인하는 함수로 대체한다.

- 검색 스레드: frontier 선택, helper task 제출, 이전 페이지 remaining 연산, 완료 확인, 현재 목표 노드 처리.
- 헬퍼 스레드: 작업을 수신하고 해당 페이지의 CMM-H 주소를 같은 순서로 demand load하여 준비한 후 완료를 게시한다. 검색 상태, PQ 거리, `visited`, `retset`, `full_retset`은 읽거나 수정하지 않는다.
- 검색 시작 전 헬퍼 1개를 생성하고 모든 쿼리에서 재사용한다. 검색 스레드와 다른 고정 vCPU를 사용한다. VM 호스트 pinning도 기존 III-B절과 같은 원칙을 적용한다.
- helper에게 전달한 batch의 생명주기를 보장한다. 특히 `curr` 벡터를 move/clear 하기 전에 완료를 확인한다.

```cpp
while (s.k < s.cur_list_size && s.num_pages_selected < io_limit) {
    unsigned nk = s.cur_list_size;
    Batch curr = choose_frontier(s, W);
    s.num_pages_selected += curr.size();

    // submit은 read가 끝날 때까지 기다리지 않음.
    auto ticket = curr.empty() ? NoTicket : helper.submit(curr);

    // helper가 curr 페이지를 준비하는 동안 검색 스레드가 prev 연산.
    for (const auto& p : prev) process_remaining(p, s, nk);
    prev.clear();

    // 원본 get_events에 해당. 다음 페이지 사용 직전 한 번만 기다림.
    if (ticket != NoTicket) helper.wait(ticket);
    for (const auto& p : curr) process_target(p, s, nk);

    prev = std::move(curr);
    s.k = (nk <= s.k) ? nk : s.k + 1;
}
return finish_topk_like_starling(s);
```

**submit 직후 wait하면 안 된다.** 기존 IV-F의 `H=W` helper와 동일하게 모든 읽기 완료 후에 연산을 시작한다면 읽기–연산 파이프라인이 사라진다.

### 7.2 타임라인

```text
NAND             |=============== P2 ===============|
Helper thread    | touch P2 / EPT fault              | done
Search thread    | submit | P1 remaining | wait      | P2 target |
                         <--- NAND/연산 중첩 --->
```

P1 remaining 연산이 충분히 길면 `wait`가 거의 0이 될 수 있다. 반대로 첫 라운드처럼 이전 페이지가 없는 경우 또는 연산량이 적은 경우에는 대부분의 읽기 대기가 남는다. 결과를 사전에 보장하지 않는다.

### 7.3 헬퍼의 구체적인 구현 지시

초기 구현은 batch 하나만 in-flight로 유지하는 SPSC(single producer/single consumer) mailbox를 권장한다. 복잡한 thread pool, work stealing, 여러 쿼리의 동시 prefetch는 필요하지 않다. `std::mutex` + `condition_variable`로 정확성을 검증한 후, 측정에서 wakeup 지연이 지배적이라면 atomic mailbox의 busy-spin 버전을 추가한다. 논문에서 실제 사용한 방식과 CPU 자원 비용을 명시한다.

아래는 C++11 이상에서 적용할 수 있는 구조의 예시이다. `Batch`, `prepare_batch()` 및 pinning/로그는 위에서 정의한 로컬 코드에 연결해야 한다. `submit()` 호출자는 검색 스레드 하나이고, 한 번에 한 batch만 제출하는 것을 전제로 한다.

```cpp
class PagePrefetchHelper {
public:
    using Ticket = uint64_t;
    // 실제 구현에서 worker는 시작 시 CPU affinity를 설정하고 ready 신호를 보냄.
    PagePrefetchHelper() : worker_([this] { run(); }) {}
    ~PagePrefetchHelper() { shutdown(); }

    Ticket submit(const Batch& batch) {
        std::unique_lock<std::mutex> lk(mu_);
        if (stopping_ || failed_ || issued_ != completed_ || batch.empty())
            throw std::logic_error("helper submit invariant violated");
        jobs_ = batch; // 작은 page metadata 복사, 인덱스 데이터 복사 아님
        ++issued_;
        const auto id = issued_;
        lk.unlock();
        cv_job_.notify_one();
        return id;
    }

    void wait(Ticket id) {
        std::unique_lock<std::mutex> lk(mu_);
        cv_done_.wait(lk, [&] { return completed_ >= id || failed_; });
        if (failed_) std::rethrow_exception(failed_);
    }

    void shutdown() noexcept {
        {
            std::lock_guard<std::mutex> lk(mu_);
            stopping_ = true;
        }
        cv_job_.notify_all();
        if (worker_.joinable()) worker_.join();
    }

private:
    void run() noexcept {
        // pin_this_thread(helper_cpu);  // 실제 코드에서는 실패도 전파
        for (;;) {
            Batch batch;
            Ticket id;
            {
                std::unique_lock<std::mutex> lk(mu_);
                cv_job_.wait(lk, [&] { return stopping_ || issued_ != completed_; });
                if (issued_ == completed_ && stopping_) return;
                id = issued_;
                batch.swap(jobs_);
            } // NAND read 동안 mutex를 잡지 않는다.
            try {
                prepare_batch(batch); // 동일한 touch_page, 동일한 page 순서
            } catch (...) {
                {
                    std::lock_guard<std::mutex> lk(mu_);
                    failed_ = std::current_exception();
                    stopping_ = true;
                }
                cv_done_.notify_all();
                return;
            }
            {
                std::lock_guard<std::mutex> lk(mu_);
                completed_ = id;
            }
            cv_done_.notify_one();
        }
    }
    std::mutex mu_;
    std::condition_variable cv_job_, cv_done_;
    Batch jobs_;
    Ticket issued_ = 0, completed_ = 0;
    bool stopping_ = false;
    std::exception_ptr failed_;
    std::thread worker_; // 다른 멤버 초기화가 끝난 뒤 생성하도록 마지막에 선언
};
```

이 코드는 구조 예시이며, 메모리 access fault에 의한 SIGBUS/SIGSEGV 같은 프로세스 수준 오류까지 C++ 예외로 처리하는 코드는 아니다. 그런 실패는 실행 오류로 기록하고 실험을 중단한다. 실제 구현에서는 `shutdown`과 `submit`의 동시 호출을 금지하며, 쿼리 종료 전 해당 ticket을 반드시 drain한다. mutex는 메타데이터 복사와 상태 전환에만 사용한다. `prepare_batch` 중 mutex를 유지하면 검색 스레드가 submit 또는 완료 확인 경로에서 불필요하게 직렬화될 수 있다.

busy-spin 최적화를 선택할 경우:

- 공유 slot에 job metadata를 먼저 저장한 뒤 `issued.store(seq, std::memory_order_release)`로 게시하고, helper는 `acquire`로 읽는다.
- helper가 모든 load를 완료한 뒤 `completed.store(seq, release)`; 검색 스레드는 `acquire`로 확인한다.
- sequence number로 이전 batch의 완료 신호와 혼동하는 ABA 문제를 방지한다. `issued == completed`에서만 slot을 재사용한다.
- stop 신호와 drain, thread join, CPU pinning, `_mm_pause()` 및 캐시라인 분리(예: `alignas(64)`)를 적용한다.
- busy-spin의 전체 CPU core 점유를 숨기지 않는다. 검색 스레드+헬퍼 CPU 시간과 wall-clock latency를 함께 측정한다. 가능하면 idle helper를 포함한 대조군도 둔다.

이 방식은 별도 CPU가 NAND miss를 기다리는 동안 검색 스레드가 실행을 계속한다는 의미에서 SW prefetch를 모사한다. Cylon+가 동시 fault를 처리할 수 있더라도 main thread가 이전 페이지에 미스를 일으키면 검색 스레드도 멈출 수 있다. 원본 Cylon의 BQL 처리 및 VM 동작에 따른 영향과 실제 장치 차이를 분리해야 한다.

## 8. 공통 코드 구성 및 추가할 실행 옵션

두 버전의 검색 루프를 각각 복사하여 장기적으로 유지하지 않는다. 위 버전별 의사 코드는 동작을 설명한 것이다. 실제 구현은 아래와 같이 **검색 루프 하나와 backend/모드 분기만** 둔다. 원본 알고리즘과 같은 논리적 실행 위치를 보장하고 향후 변경 시 두 모드가 달라지는 것을 방지한다.

```cpp
enum class PageAccessMode {
    SyncLoad,           // PS-Load
    HelperPrefetch,     // PS-HelperPrefetch
    LateLoad,           // optional: 처음 사용할 때 직접 load
    HelperImmediateWait // optional: submit 직후 완료 대기
};

Batch prev;
while (s.k < s.cur_list_size && s.num_pages_selected < io_limit) {
    unsigned nk = s.cur_list_size;
    Batch curr = choose_frontier(s, W);
    s.num_pages_selected += curr.size();

    std::optional<uint64_t> ticket;
    if (!curr.empty()) {
        switch (mode) {
            case PageAccessMode::SyncLoad:
                prepare_batch(curr);
                break;
            case PageAccessMode::HelperPrefetch:
                ticket = helper.submit(curr);
                break;
            case PageAccessMode::HelperImmediateWait:
                helper.wait(helper.submit(curr));
                break;
            case PageAccessMode::LateLoad:
                break; // target 처리에서 최초 실제 load
        }
    }

    for (const auto& p : prev) process_remaining(p, s, nk);
    prev.clear();
    if (ticket) helper.wait(*ticket);
    for (const auto& p : curr) process_target(p, s, nk);
    prev = std::move(curr);
    s.k = (nk <= s.k) ? nk : s.k + 1;
}
return finish_topk_like_starling(s);
```

LateLoad는 의도적인 touch를 하지 않으므로 물리 load 명령 수 및 최초 cacheline이 달라질 수 있다. 준비 시점만 통제하려면 추가 `LatePrepare` 모드로 remaining 이후 `prepare_batch(curr)`를 호출하고 target을 처리해도 된다. 둘을 혼동하지 않는다.

### 8.1 파일 구성 제안(로컬 실제 구조에 맞춰 조정)

| 제안 파일 | 구현 내용 |
|---|---|
| `page_search_cmmh.h/.cpp` | 공통 Page Search 루프, `choose_frontier`, `process_target`, `process_remaining`, `finish_topk` |
| `page_layout.h/.cpp` | 기존 node mapping을 재사용하고 page→slot→node ID 역매핑 생성/검증 |
| `page_access.h/.cpp` | direct CMM-H 주소 계산, `touch_page`, `prepare_batch`, mode 선택 |
| `page_prefetch_helper.h/.cpp` | 지속 실행 헬퍼, mailbox, ticket, 완료 대기, pinning, 종료 처리 |
| `page_search_stats.h/.cpp` | query/round 단위 stats, 버퍼링 trace |
| 기존 search CLI/benchmark | `--search-algorithm page`, 실행 모드, W/use_ratio/trace 옵션 연결 |
| 기존 Cylon+ FTL/EPT trace | NAND 요청 시작/완료, LPN/PPA/LUN, 요청 origin 구분을 위한 이벤트 |

실제 Starling 원본과 동일한 `src/page_search.cpp` 안에 새 backend를 추가하는 방식도 가능하다. 현재 CMM-H 코드 경로를 먼저 조사하고 기존 거리 함수, PQ 테이블, NUMA 할당, 인덱스 로드 및 헬퍼 pinning 모듈을 최대한 재사용할 것. 기존 Beam Search 결과 재현성에 영향이 없도록 별도의 알고리즘 옵션을 사용한다.

### 8.2 CLI 예시(아직 구현되지 않은 옵션)

```bash
# 공통 실험 설정 예시: 실제 실행 파일/옵션명에 맞춰 수정할 것.
COMMON_ARGS=(
  --search-algorithm page --dataset BIGANN360M --layout starling
  --L 300 --K 10 --W 1 --use-ratio 1.0 --queries 10000
  --search-threads 1 --mem-L 0 --host-node-cache 0 --next-n 0
  --page-access direct --query-seed 42
)
./search_cmmh "${COMMON_ARGS[@]}" --page-mode sync-load --helpers 0
./search_cmmh "${COMMON_ARGS[@]}" --page-mode helper-prefetch --helpers 1
# 추가 대조군
./search_cmmh "${COMMON_ARGS[@]}" --page-mode helper-immediate-wait --helpers 1
./search_cmmh "${COMMON_ARGS[@]}" --page-mode late-load --helpers 0
```

Cylon의 `prefetch_degree=0`은 VM/device 설정에서 지정하며 CLI에서 단순히 `--next-n 0`만 전달했다고 적용되었다고 간주하지 않는다. 실제 device 설정을 로그에 남긴다. 기존 IV-F의 Beam Search helper도 비활성화한다.

## 9. 실험 환경 및 비교 조건

### 9.1 기본 실험 설정

현재 수정본의 Table 1/2, III절과 동일한 설정을 최대한 유지한다. W=1을 첫 번째 조건으로 선정하는 것은 이번 IV-A에서 기존 IV-F의 읽기–읽기 병렬화와 혼동하지 않고 순수하게 읽기–연산 중첩을 확인하기 위한 설계 선택이다. 원본의 일반적인 batch pipeline에 대한 재현성은 W=4로 추가 평가한다.

| 파라미터 | 기본값 | 비고 |
|---|---|---|
| Dataset | BIGANN360M | DEEP180M은 추가 실험 |
| Index layout | Starling BNF | 기존 그래프/원본 벡터/PQ 그대로 사용 |
| Search algorithm | Page Search | 동일한 공통 구현 |
| L / K | 300 / 10 | 원래 논문과 동일 |
| W | 1, 이후 4 | W=2, 8은 필요 시 추가 |
| use_ratio | 1.0 | 원본 기본값, 동일 페이지의 remaining 이웃 확장 |
| mem_L / host node cache | 0 / 0 | navigation graph 및 명시적 호스트 노드 캐시 비활성화 |
| io_limit | UINT32_MAX | 원본 종료 규칙 유지 |
| Query count | 10,000 | 동일한 실제 query ID 및 순서 |
| Search threads | 1 | 쿼리 간 병렬성 배제 |
| Helper threads | 0 또는 1 | W와 무관하게 1개만 사용 |
| Emulator | Cylon+ | 두 모드 모두 동일한 빌드/설정 |
| Guest vCPU | 16 | 기존 설정 유지 |
| Guest DRAM / CMM-H capacity | 96 GiB / 96 GiB | 기존 설정 |
| Device cache | 4,915 MiB, 16-way, FIFO | 기존 설정 |
| NAND page / read latency | 4 KiB / 40 μs | 기존 설정 |
| NAND channels / LUNs | 8 / 64 | 기존 설정 |
| Next-N | 0 | 모두 비활성화 |
| Repetition | 각 모드 최소 3회, 가능하면 5회 | 동일 조건 paired runs, 실행 순서 교차 |

CMM-H 영역에 원본 인덱스의 first touch/초기화가 끝난 후 Cylon cache reset 및 NAND counter reset을 각 독립 실행에서 동일하게 수행한다. CPU 캐시/TLB 및 일반 DRAM 준비 상태도 가능한 한 같은 절차로 맞춘다. cache reset이 FTL 매핑을 변경하는지, NAND read count가 초기화 과정의 읽기를 포함하는지 먼저 확인한다. 기존 방식과 같이 쿼리 사이에 장치 캐시를 유지하는 실험을 주 결과로 사용하고, 각 query마다 캐시를 초기화하는 cold-query 실험은 별도 조건으로만 추가한다. 반복 실행 사이 cache state가 이어지지 않게 주의한다.

### 9.2 실험 우선순위

| ID | 실험 | 구성 | 확인할 내용 |
|---|---|---|---|
| E0 | 단일 페이지 준비 microbenchmark | demand touch → 후속 load; helper touch → main load; DRAM-only control | 첫 load가 장치 캐시를 적재하는지, 후속 NAND miss가 사라지는지 |
| E1 | 알고리즘 검증 | 작은 인덱스, SSD 원본 또는 원본을 이식한 DRAM reference, 두 CMM-H 모드 | frontier/target/remaining/Top-K 동일성 |
| E2 | 기본 성능 | PS-Load vs PS-HelperPrefetch, BIGANN W=1 | 읽기–연산 중첩 효과, 정확도, 읽기 수, CPU 비용 |
| E3 | helper 대조군 | PS-HelperImmediateWait, 동일 H=1 | 별도 CPU 사용 및 작업 전달 비용과 실제 overlap 분리 |
| E4 | demand 기준선 검증 | PS-LateLoad, 선택적으로 LatePrepare | 동기식 읽기 위치에 의한 인위적인 성능 차이 여부 확인 |
| E5 | batch 조건 검증 | E2/E3의 W=4 | 원본의 multi-page frontier에서도 효과가 나타나는지 |
| E6 | 연산량 변화(추가) | use_ratio=0, 0.5, 1.0 또는 DEEP180M | 중첩 가능한 연산량과 개선 효과의 관계 |
| E7 | snapshot 대조(필요 시) | PS-Snapshot-Sync vs PS-Snapshot-Async | 이전 페이지 재읽기 및 호스트 복사 영향 분리 |
| E8 | SSD 대조(가능 시) | 원본 Starling Async vs submit 직후 get_events하는 Sync | 실제 SSD에서 파이프라인의 효과가 재현되는지 |

최소 제출용 구현은 E0/E1/E2이며 E3/E4의 작은 규모 대조 실험을 강하게 권장한다. E5는 기존 논문 W=4 조건과의 연결을 위해 가능한 한 포함한다. 나머지는 결과에 따라 결정한다. E6에서 use_ratio를 바꾸면 검색 경로와 Recall도 바뀔 수 있으므로 같은 ratio 내의 두 모드만 인과적으로 비교한다. `use_ratio=0`은 remaining의 exact distance 계산까지 제거하는 조건이 아니다.

실제 SSD를 별도로 측정할 수 있다면 E8의 두 조건은 동일 인덱스, 쿼리, W, 캐시 및 검색 규칙을 사용하고 `get_events()` 위치만 변경한다. SSD와 CMM-H의 절대 latency 차이는 장치 종류, 에뮬레이션 오버헤드, 캐시 상태 등까지 통제하지 않으면 인터페이스의 효과로 단정할 수 없다. SSD 실측을 하지 않는다면 원본 코드와 논문을 근거로 파이프라인 동작만 비교하고 CMM-H의 실측 결과는 CMM-H 내부 비교로 제한한다.

## 10. 반드시 수집해야 하는 측정 지표와 계측 방법

### 10.1 Query-level 지표

| 지표 | 정의 및 주의 사항 |
|---|---|
| Recall@10 | 동일 ground truth, K=10. 두 모드에서 결과 ID/거리도 비교 |
| Mean/P50/P95/P99 latency | 검색 호출 시작부터 Top-K 반환까지 wall clock. per-query 평균과 반복 간 분산 보고 |
| Selected pages/query | `frontier`에 선택한 페이지 수. Starling의 `num_ios`에 대응하지만 NAND 읽기 횟수와 동일하지 않음 |
| Target/remaining nodes/query | 각각 exact distance 수행 노드 수 |
| Expanded nodes/query | 이웃 확장 수행 노드 수. target/remaining 구분 |
| PQ/exact distance computations/query | 실제 연산량. 두 모드에서 일치해야 함 |
| Total NAND reads/query | Cylon+ FTL이 실제 발생시킨 전체 읽기 수. helper가 유발한 demand read도 포함 |
| Helper-origin NAND reads | helper가 유발한 cache miss의 NAND 읽기 수; 별도 trace 또는 request origin 태그로 집계 |
| Main-origin NAND reads | 검색 스레드의 준비/target/remaining 단계에서 발생한 NAND 읽기 수 |
| Re-fetch count | 같은 쿼리/페이지에서 추가 NAND read 발생한 경우. 특히 remaining 단계 확인 |
| Page readiness wait | 검색 스레드의 동기 준비 시간 또는 비동기 완료 대기 시간 |
| CPU time | 검색 스레드와 helper 각각의 thread CPU time, 두 값의 합(필요 시 VM host CPU time 포함) |

Cylon의 기존 Demand/Prefetch 카운터에서 `prefetch`는 Next-N 장치 정책을 의미한다. 이번 helper는 일반 load를 사용하므로 실제 NAND read가 발생하면 일반 demand 카운터에 잡힐 수 있다. 이를 기존 Next-N prefetch read와 혼합하지 않는다. 논문에서는 `total NAND reads` 및 가능하면 `helper-triggered NAND reads`를 구별하여 표시한다. 기존 총 NAND 읽기 counter가 다른 스레드 요청을 함께 집계하는지 검증한다.

### 10.2 Round-level 타임스탬프

게스트 애플리케이션에서 `CLOCK_MONOTONIC_RAW` 또는 검증된 단조 고해상도 clock을 사용한다. main과 helper는 같은 clock domain의 timestamp를 사용한다. 예시 이름:

| 이벤트 | 기록 주체 | 의미 |
|---|---|---|
| `frontier_selected` | main | 현재 batch 확정 시각 |
| `submit_begin`, `submit_end` | main | helper 작업 게시 또는 동기식 prepare 호출 전후 |
| `read_begin`, `read_end` | main 또는 helper | 각 페이지 실제 touch 호출 직전 및 직후 |
| `remaining_begin`, `remaining_end` | main | 이전 batch의 나머지 노드 처리 구간 |
| `wait_begin`, `wait_end` | main | 다음 batch 완료 확인 구간 |
| `target_begin`, `target_end` | main | 현재 batch의 목표 노드 처리 구간 |
| `batch_done` | helper | 해당 ticket의 완료 게시 시점 |
| `nand_start`, `nand_end` | Cylon FTL | 모델상 NAND 서비스 시작/완료 시점 |

두 모드에서 모든 query의 큰 구간 timestamp를 수집하고, round/page별 상세 trace는 고정된 샘플(예: 각 실행의 1–200, 4,901–5,100, 9,801–10,000번째 query)을 활용한다. `printf`/파일 쓰기/동기 로깅을 inner loop에 넣지 않고, thread-local 메모리에 기록한 후 실행이 끝난 뒤 저장한다. 상세 tracing ON/OFF에서 latency 차이를 확인하고, 본 성능 수치는 tracing 최소화 또는 OFF 상태에서 얻는다.

### 10.3 실제 중첩 시간 계산

먼저 게스트 관점에서 다음을 계산한다. 읽기 구간 `R=[read_begin, read_end]`, 이전 페이지 처리 구간 `C=[remaining_begin, remaining_end]`에 대해

```text
O(R,C) = max(0, min(R.end,C.end) - max(R.start,C.start))
```

이는 **helper의 실제 load 호출 구간과 검색 스레드의 remaining 처리 구간이 겹친 경과 시간**이다. `submit_begin`부터 완료까지 전체를 NAND 서비스 시간이라고 부르면 안 된다. 또한 remaining 구간은 PQ lookup, 일반 메모리 접근, 페이지 재읽기 등도 포함하므로 순수 CPU 연산 시간으로 단정하지 않는다. W>1에서는 page별 읽기 구간의 합집합과 remaining 구간의 교집합으로 wall-clock overlap을 계산한다. 중첩 분모가 0인 경우는 N/A로 보고한다.

NAND 서비스 수준 분석은 Cylon FTL의 실제 모델상 service interval `N`을 사용한다. 여러 NAND interval의 합집합을 `union(N)`이라고 할 때:

```text
T_NAND_busy    = measure(union(N))
T_overlap_NAND = measure(union(N) ∩ C)
R_overlap_NAND = T_overlap_NAND / T_NAND_busy
```

읽기–연산 중첩은 기존 IV-F의 평균 NAND 서비스 중첩도(동시에 진행되는 읽기의 수)와 다른 지표이다. 게스트 clock과 Cylon host clock은 원점, rate, VM pause 특성이 다를 수 있으므로 **직접 빼거나 비교하지 않는다.** FTL이 기록하는 모델상 완료 timestamp가 실제 완료 통지 시점인지도 확인한다. 같은 host clock domain에 매핑할 수 있는 guest marker/동기화 경로를 추가하거나 offset 및 drift를 검증한 후에만 NAND–연산 중첩을 직접 계산한다. 구현하기 어렵다면 guest load–remaining overlap과 host NAND service trace를 별도로 보고하며, 실제 NAND 서비스와 CPU 연산의 정확한 교집합은 측정하지 않았다고 명시한다.

선행 읽기 준비 효과에 대한 지표:

```text
T_exposed_sync    = prepare_batch의 검색 스레드 경과 시간
T_exposed_async   = helper.wait의 검색 스레드 경과 시간
T_submit          = helper.submit의 경과 시간
T_residual_miss   = target/remaining 단계의 추가 device miss (가능하면 별도 계측)
```

동기 prepare와 async wait에는 캐시라인 접근, queue/scheduling 및 동기화 오버헤드가 포함될 수 있다. `wait`가 0에 가깝다고 실제 NAND 읽기가 없었다는 뜻은 아니다. 실제 latency 감소는 query end-to-end 시간에서 확인한다. 이론적으로 독립적인 read와 compute 시간 `R,C` 및 추가 비용 `H`를 가정하면 serial≈R+C, overlap≈max(R,C)+H이다. 이는 분석 모델이며 결과 예측치나 실측값이 아니다.

### 10.4 Breakdown 구성

검색 스레드의 시간축에 서로 겹치지 않는 구간만 누적한다.

- Frontier 선택 및 기타 검색 처리
- 페이지 준비/완료 대기(main에서 노출된 wait; 동기 준비 전체 또는 비동기 wait)
- 이전 페이지의 remaining 처리
- 현재 페이지의 target 처리
- helper submit/metadata 관리 비용

동기 `prepare`와 비동기 `wait`를 하나의 레이블로 묶을 경우 `Exposed page preparation/wait time`으로 표시한다. target/remaining에 추가 NAND miss가 들어갔다면 해당 단계의 시간에 포함된다고 설명한다. 별도로 분리하려면 miss 시간을 해당 단계에서 빼고 중복 집계하지 않는다. helper read interval은 main의 remaining과 겹치므로 누적 막대에 추가하지 않고 별도 overlap plot이나 timeline에 나타낸다.

### 10.5 로그 스키마 제안

```text
query_stats.csv:
run_id,mode,dataset,W,use_ratio,query_id,latency_ns,recall_at_10,
selected_pages,target_nodes,remaining_nodes,expanded_nodes,pq_cmps,exact_cmps,
main_prepare_ns,helper_submit_ns,helper_wait_ns,remaining_ns,target_ns,
main_cpu_ns,helper_cpu_ns

round_events.csv:
run_id,query_id,round_id,batch_seq,mode,thread_id,vcpu,event,ts_ns,
page_id,target_id,slot

nand_trace.csv:
run_id,req_id,origin_vcpu,device_lpn,ppa,channel,lun,service_start_ns,
service_end_ns,completion_ns,request_type
```

`origin_vcpu`, `query_id`, `round_id` 등의 상관관계가 기존 Cylon에서 직접 제공되지 않을 수 있다. vCPU pinning 및 explicit trace marker로 연결을 검증한다. trace 연결이 불확실하면 추정으로 helper/main별 NAND count를 제시하지 말고 우선 전체 NAND count를 보고한다. `CLOCK_THREAD_CPUTIME_ID`는 guest에서 관측한 스레드 CPU 시간이며 host QEMU/FTL CPU time까지 포함하지 않는다. VM stall이 guest CPU accounting에 어떻게 반영되는지 검증하고, 실제 자원 비용을 비교하려면 host vCPU/FTL/poller CPU 시간도 함께 기록한다.

## 11. 코드 검증 및 실험 성공 조건

### 11.1 기능 검증 (성능 측정 이전)

- [ ] 기존 레이아웃의 page/slot/node 역매핑과 실제 node record byte offset이 일치한다.
- [ ] BIGANN 및 DEEP 레코드 크기, vector/nhood offset, padding slot 처리가 올바르다.
- [ ] CMM-H index를 수정하는 코드가 없다. 전체 또는 표본 hash를 검색 전후에 확인한다(성능 측정 구간 밖에서 수행).
- [ ] PQ 초기화, medoid, candidate insertion, pruning, tie-breaking이 원본 Starling과 대응한다.
- [ ] `visited` 및 `page_visited`가 독립적으로 동작한다.
- [ ] 원본과 동일한 frontier 선택 시점 및 remaining/target 연산 순서를 유지한다.
- [ ] 빈 frontier에서도 이전 batch를 처리하고 원본 `k` 갱신을 수행한다.
- [ ] 첫 round/마지막 round, singleton page, duplicate candidate, 이미 방문한 page, 빈 batch를 처리한다.
- [ ] 원본의 tail 처리 규칙을 유지하거나 변경을 양쪽 모두에 동일하게 반영하고 명시한다.
- [ ] 두 모드의 query별 Top-K ID/거리, frontier page/target 순서, exact/PQ 연산 수 및 expanded-node 수가 같다.
- [ ] 실제 사용한 결과의 Recall을 별도 ground truth로 검증한다(Beam Search와 Page Search의 Recall이 같을 필요는 없다).

알고리즘 검증은 우선 작은 인덱스에서 원본 SSD Starling/동일 메모리 reference와 round-by-round trace를 비교한다. 아래와 같이 query/round 순서를 digest로 저장해 대규모 실행에서 검사할 수 있다.

```text
q=17 round=3 frontier=[(page=22,target=120),(page=90,target=87)]
prev_remaining_exact_ids=[...]
prev_remaining_expansion_ids=[...]
target_ids=[120,87]
k_before=2 k_after=0
```

소수점 오차나 동률 때문에 독립 빌드의 Top-K 순서가 다를 수 있으므로 tie 처리와 거리 허용 오차를 먼저 정의한다. 동일한 CMM-H 공통 검색 구현의 두 모드에서 차이가 나면 단순 tie라는 이유로 넘어가지 않고 탐색 trace를 비교한다.

### 11.2 helper / 에뮬레이터 검증

- [ ] helper는 시작 시 한 번 생성되고 다른 vCPU에 고정된다.
- [ ] 검색 스레드의 submit 반환은 helper의 NAND 완료를 기다리지 않는다.
- [ ] `remaining_begin` 이전에 helper 작업이 게시된다.
- [ ] 동일 batch에서 prepare가 두 번 발행되거나 요청이 누락되지 않는다.
- [ ] helper가 읽는 동안 main은 실제로 실행할 수 있다. 두 스레드의 timestamp로 확인한다.
- [ ] 모든 target 데이터 사용 전에 해당 ticket의 완료가 확인된다.
- [ ] helper가 CMM-H 주소를 실제 load하며, compiler 최적화로 제거되지 않는다.
- [ ] 큐 full, shutdown, query 종료, 에러 발생 시 deadlock이나 남은 요청이 없다.
- [ ] cache hit/miss, 페이지 touch 및 helper 완료 이후 main의 다른 cacheline 접근에서 예상한 NAND count가 관찰된다.
- [ ] 동일/서로 다른 LUN 및 같은 cache set 충돌에서 Cylon+ 캐시 미스 처리와 중복 요청 처리에 이상이 없다.
- [ ] 각 모드에서 Next-N 및 기존 IV-F Beam helper가 활성화되지 않았음을 확인한다.

최소 E0 예시: cache reset 후 P1 한 캐시라인을 main이 touch하고 P1 내 다른 cacheline에 접근하여 NAND read count delta를 기록한다. 같은 조건에서 helper가 P1을 touch하고 완료를 확인한 후 main이 다른 cacheline에 접근한다. 캐시가 유지되었다면 일반적으로 첫 touch만 NAND read를 발생시킬 것으로 기대되지만 실제 trace로 검증한다. CPU cache hit만 보고 장치 cache hit로 판단하지 않는다.

### 11.3 성능 해석 조건

- 정상적인 실험: 동일 탐색 trace/정확도 및 비슷한 전체 NAND read count에서 helper 모드의 읽기–remaining overlap이 증가하고 main의 exposed wait와 latency가 줄어드는지 평가한다.
- 전체 NAND read count가 다르면: direct-access의 재읽기, 준비 시점 변화에 따른 캐시 교체, 동시 miss 중복 또는 구현 오류를 먼저 조사한다. 같은 검색 경로에서 NAND read가 반드시 같아야 한다고 가정하지 않는다.
- overlap은 있으나 latency가 줄지 않으면: remaining 연산량, helper queue/scheduling, 추가 CPU cache coherence 비용, residual miss, submit/wait 비용을 비교한다. CMM-H의 선행 읽기 이득이 제한적인 조건으로 보고할 수 있다.
- helper의 NAND read 수가 기존보다 증가하는 경우: Next-N이 꺼져 있고 frontier 외에 읽는 페이지가 없는지, same-page 재읽기가 발생했는지 확인한다.
- E3(즉시 기다리는 helper)에서도 크게 개선된다면: CPU placement/캐시 상태 또는 데이터 이동 방식 등 overlap 이외의 요인이 있는지 조사한다. E2의 개선 전체를 overlap의 효과로 해석하지 않는다.
- PS-LateLoad가 동기 prepare보다 빠르다면: 동기 준비를 추가한 기준선의 부가 비용을 명시하고 helper와 late baseline 결과도 함께 제시한다.

실험 성공은 반드시 speedup을 얻는 것이 아니라 **두 실행 방식의 차이를 통제한 상태에서 실제 중첩의 유무, 성능 및 비용을 정량화하는 것**이다.

## 12. 논문에 사용할 그림 및 표

### 그림 A — SSD와 CMM-H의 Page Search 파이프라인

```text
(a) SSD / async I/O (원본)
SSD I/O          |========== next P2 read ==========|
Search thread    |submit| prev P1 remaining | wait  | P2 target |

(b) CMM-H / synchronous load
NAND             |========== next P2 read ==========|
Search thread    | touch / stall                    | P1 remaining | P2 target |

(c) CMM-H / helper-prefetch
NAND             |========== next P2 read ==========|
Helper           | touch / wait for load            | done
Search thread    |submit| prev P1 remaining | wait  | P2 target |
```

위는 개념도이며 실측 시간 비율을 표시한 것이 아니다. W=1을 예로 들고 W>1에서는 batch 단위의 파이프라인임을 설명한다.

- 국문: SSD 및 CMM-H에서 Page Search의 읽기와 연산 실행 방식 비교.
- 영문: Comparison of read and computation execution strategies for Page Search on SSDs and CMM-H.

### 그림 B — CMM-H의 검색 지연 Breakdown

- x축: PS-Load, PS-HelperPrefetch (가능하면 PS-HelperImmediateWait, PS-LateLoad 추가)
- y축: Mean search latency (ms/query)
- 막대: main thread의 exposed page preparation/wait, remaining, target, other
- W=1과 W=4를 별도의 그룹으로 구성하거나 두 그래프로 분리한다.
- 반복 간 평균과 변동 범위를 표시한다.
- SSD 실측이 없는 경우 SSD 결과 막대를 만들지 않는다.

### 그림 C — 읽기–연산 중첩 및 남은 대기 시간

- (a) 쿼리당 평균 read–remaining overlap(μs/query) 또는 대표 round 실측 timeline
- (b) 쿼리당 평균 exposed wait 및 helper queue delay(μs/query)
- guest trace만으로 계산할 경우 범례를 `Helper load–remaining overlap`으로 표시한다. NAND service와 실제로 동기화한 trace를 사용했을 때만 `NAND read–computation overlap`이라고 표기한다.

### 표 — 검색 작업량 및 읽기 수 검증(측정 후 채울 양식)

| Metric | PS-Load | PS-HelperPrefetch | PS-HelperImmediateWait | PS-LateLoad |
|---|---:|---:|---:|---:|
| Recall@10 (%) | TBD | TBD | TBD | TBD |
| Mean latency (ms/query) | TBD | TBD | TBD | TBD |
| Selected pages/query | TBD | TBD | TBD | TBD |
| Total NAND reads/query | TBD | TBD | TBD | TBD |
| Expanded nodes/query | TBD | TBD | TBD | TBD |
| Exact distance evaluations/query | TBD | TBD | TBD | TBD |
| PQ distance evaluations/query | TBD | TBD | TBD | TBD |
| Main exposed preparation/wait (μs/query) | TBD | TBD | TBD | TBD |
| Read–remaining overlap (μs/query) | TBD | TBD | TBD | TBD |
| Main CPU time (ms/query) | TBD | TBD | TBD | TBD |
| Helper CPU time (ms/query) | N/A | TBD | TBD | N/A |

## 13. IV-A 본문에 반영할 논리 및 한계

기존 호스트 데이터 전송량 비교를 제거하고 다음 순서로 IV-A를 작성한다.

1. Starling Page Search의 비동기 I/O 파이프라인을 설명한다. 다음 frontier 선택 및 I/O 제출 → 이전 페이지 remaining 연산 → I/O 완료 대기 → 현재 목표 노드 처리.
2. CMM-H의 load/store 인터페이스는 I/O 스택을 우회할 수 있지만, 일반 동기식 load로 단순 이식하면 요청 발행과 데이터 소비를 기존 비동기 I/O처럼 분리하기 어렵다는 점을 설명한다. 실제 CPU의 MLP와 Cylon의 동기 EPT fault를 구분한다.
3. 실제 CMM-H의 명시적 SW prefetch 가능성을 선행 연구에 근거해 설명한다. 현재 사용한 Cylon 코드에 해당 API가 없으므로 helper load로 비동기 준비를 모사했다고 명시한다. 실제 SW prefetch 명령의 구현 자체를 제안하거나 그 지연을 검증한 것이 아님을 밝힌다.
4. 같은 Starling Page Search의 두 CMM-H 구현 및 데이터 준비 방식을 설명한다. W=1, H=1로 읽기–연산 중첩을 우선 격리하고 W=4를 추가 검증한다.
5. 결과를 통해 실제 중첩 시간, 노출된 대기 시간, NAND read count, 전체 검색 지연과 CPU 자원 비용의 관계를 분석한다.
6. 다음 IV-B 이후에서는 별도의 DiskANN Beam Search 실험을 통해 NAND read count 절감과 read–read overlap의 효과 및 상호작용을 분석한다고 연결한다. Page Search 실험의 결과를 Beam Search의 결과로 혼동하지 않는다.

본문에 사용할 수 있는 결과 이전의 서술 예시:

> 기존 SSD 기반 그래프 ANNS인 Starling은 Page Search에서 다음 탐색 대상 페이지에 대한 비동기 I/O를 발행한 뒤 이전 반복에서 읽은 페이지의 나머지 노드를 처리하여 읽기와 검색 연산을 중첩한다. 그러나 SSD의 비동기 I/O를 CMM-H에 대한 일반적인 동기식 load 기반 접근으로 대체하면 기존과 같이 요청 발행과 데이터 사용을 명시적으로 분리하기 어렵다. 본 연구에서는 이러한 실행 방식의 차이를 분석하기 위해 Starling의 Page Search를 CMM-H 기반 검색 경로에 적용하고, 동기식 데이터 준비 방식과 헬퍼 스레드를 이용한 비동기 선행 읽기 방식을 비교하였다. 헬퍼 스레드는 검색 스레드가 다음 탐색 대상 페이지를 선택하면 해당 페이지를 장치 캐시에 준비하기 위한 load를 수행하고, 검색 스레드는 그동안 이전 페이지의 나머지 노드에 대한 검색 연산을 진행한다. 이 구현은 실제 CMM-H의 명시적 선행 읽기와 같이 데이터 준비와 검색 연산을 독립적으로 진행하는 방식을 모사하기 위한 것이며, 별도의 CPU 자원을 사용한다는 차이가 있다.

위 문단은 구현과 검증 완료 후 논문에 사용할 초안이다. 실험 결과가 나오기 전에는 과거형으로 최종 제출하지 않는다. 측정값 및 실제 CMM-H의 API 관련 정확한 인용은 실험 완료 후 추가한다.

## 14. 구현 작업 순서 (개발자 전달용)

### Phase 1 — 원본의 검색 알고리즘 이식

- [ ] Starling `src/page_search.cpp`의 일반 `page_search()`를 기준으로 작업한다.
- [ ] 기존 DiskANN Beam Search 코드에서 PQ 계산, 후보 삽입, index mapping, query 실행/Recall 평가를 재사용한다.
- [ ] Starling BNF page layout의 page→ID 역매핑을 구성한다.
- [ ] 읽기 전용 CMM-H 레코드 처리 함수와 target/remaining 함수, frontier selection을 구현한다.
- [ ] `PS-Load`를 구현하고 small dataset/DRAM에서 원본과 검색 trace를 비교한다.

### Phase 2 — 비동기 준비 구현

- [ ] 현재 사용 중인 Cylon/Cylon+의 주소 지정형 SW prefetch 미구현을 기록한다(실제 로컬 commit/branch, 관련 소스 경로 및 확인 방식).
- [ ] `touch_page`를 구현하고 Cylon NAND counter를 이용하여 페이지 준비를 검증한다.
- [ ] 지속 실행 helper 1개, CPU affinity, batch mailbox, ticket 및 완료 대기를 구현한다.
- [ ] `PS-HelperPrefetch`를 공통 검색 루프에 연결한다. submit 직후 wait하지 않는다.
- [ ] 선택적으로 `PS-HelperImmediateWait`, `PS-LateLoad`를 구현한다.
- [ ] 두 모드의 전체 검색 trace 및 Top-K를 비교한다.

### Phase 3 — 계측과 성능 실험

- [ ] E0 마이크로벤치마크 및 E1 correctness 검증을 통과한다.
- [ ] query-level latency, Recall, expanded-node/PQ/exact count, total NAND count를 기록한다.
- [ ] 게스트 read/remaining/submit/wait 타임스탬프 및 가능하면 Cylon+ host service trace를 기록한다.
- [ ] BIGANN W=1부터 두 모드를 paired runs로 비교한다.
- [ ] E3/E4 대조군을 이용하여 helper 비용과 baseline 준비 시점의 영향을 확인한다.
- [ ] W=4 검증을 수행하고 필요한 경우 DEEP180M, use_ratio, snapshot 대조 실험을 수행한다.
- [ ] tracing의 측정 오버헤드, 추가 CPU 자원 사용, 캐시 재읽기 및 LUN 충돌을 검사한다.

### Phase 4 — 논문 반영

- [ ] 개념도 및 latency breakdown, overlap 분석을 작성한다.
- [ ] 동일한 탐색 작업량 및 NAND read count 여부를 표로 명시한다.
- [ ] 초록/서론/III절/IV-A/결론의 기존 host transfer/PCIe 분석 관련 문장을 변경한다.
- [ ] 실제 SW prefetch의 성능을 직접 평가한 것이 아니라 helper를 통한 모사임을 한계에 포함한다.
- [ ] 기존 IV-F/IV-H의 읽기–읽기 병렬성 결과는 유지하며 IV-A 결과와 구분한다.

## 15. 참고 자료 및 확인 범위

- Starling 원본 코드: [zilliztech/starling, 확인 리비전](https://github.com/zilliztech/starling/tree/17dc3e8a011533a62374445f53963e951b72883a). 구체적인 함수 및 소스 줄은 §2.1 참고.
- Starling 논문: Wang et al., *Starling: An I/O-Efficient Disk-Resident Graph Index Framework for High-Dimensional Vector Similarity Search on Data Segment*, Proc. ACM Manag. Data 2(1), 2024. [DOI](https://doi.org/10.1145/3639269).
- Cylon 논문: Yoon et al., *Cylon: Fast and Accurate Full-System Emulation of CXL-SSDs*, FAST 2026. [논문](https://www.usenix.org/system/files/fast26-yoon.pdf). 논문의 제안 인터페이스와 연구에 사용하는 실제 코드의 구현 범위를 구별할 것.
- CMM-H characterization: Zeng et al., *Performance Characterizations and Usage Guidelines of Samsung CMM-H*, IEEE Micro 45(5), 2025. [DOI](https://doi.org/10.1109/MM.2025.3591577).
- CMM-H 명시적 캐시 제어 관련 선행 연구: *Transparent DAX Mappings: Towards Automatic Kernel Bypass with CXL-Based Hybrid SSDs*. [논문 PDF](https://os.itec.kit.edu/downloads/Transparent_DAX_Mappings.pdf). 본 구현 명세에서는 실제 API의 시맨틱/성능 수치를 독립적으로 재검증하지 않았으므로 본문 인용 전 원문에서 prefetch의 요청 단위, 비동기성 및 완료 조건을 확인할 것.
- 기존 연구 설정: `VectorDB_for_CMM_H(수정본)(1).pdf`, III-A~C, IV-B, IV-F~H. 기존 인덱스 크기, R, 캐시 및 NAND 설정과 helper 기반 read-read overlap 방법을 참고하였다.

**핵심 구현 지시:** Starling의 다음 frontier 선택 위치를 유지하고, 기존 `submit_reqs()`를 동기 CMM-H load 또는 helper 비동기 작업 게시로 대체한다. 이전 페이지의 remaining 계산은 같은 위치에서 실행하고, helper 버전에서만 그 뒤에 완료 대기를 둔다. 실제 인덱스를 수정하지 않도록 이웃 목록 scratch를 분리하고, 두 모드의 논리 검색 결과가 동일함을 검증한 후 읽기–연산 중첩 및 노출 대기 시간을 측정한다.