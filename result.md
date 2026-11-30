# IV-A Page Search 실험 결과

BIGANN360M Starling BNF에서 동일한 검색 작업을 수행하는 SSD-Async, CMM-H-Load, 고정 H1 CMM-H-Prefetch와 대조군을 비교했다. 본 측정은 trace OFF, 조건당 같은 10,000쿼리 순서 3회다.

실행 ID: `iv-a-20261129-a1`. 본 측정 27회, 별도 전체 순서 trace 9회, 실제 인덱스 smoke 및 E0 3회를 수집·검산했다. 선택 실험 DEEP180M은 수행하지 않았다.

## 환경과 검증

- uint8 128D, R31, 256B record, 16 records/page, PQ32, L300/K10/T1, use_ratio=1, mem_L0/node cache0/SQ·reorder OFF.
- CMM-H: 96GiB, guest DRAM96GiB, 16vCPU, 4,915MiB 16-way FIFO, Next-N0/FTL bypass OFF, 4KiB NAND40µs, 8ch×8LUN.
- SSD: FEMU NVMe, 같은 NAND geometry·40µs, O_DIRECT+Linux AIO, 추가 host FIFO0. sector_scratch/last_pages는 유지한다.
- Main guestCPU0→hostCPU2, helper guestCPU1→hostCPU3. 서로 다른 물리 코어, 같은 NUMA. FTL12/poller13–20 분리.
- 실행 코드 `bc35203` (독립 E1 기준은 `724fbb8`), CTest10/10 PASS. AIO res/res2와 short read를 검사한다. 검색 공통 루프는 최초 구현과 같다.
- BNF 파일의 기존 seal/hash와 inode를 확인하고 원본 그래프의384개 레코드/partition sample을 대조했다. 큰 입력의 전체 해시는 다시 계산하지 않았다.
- E1은 query별 Top-K/거리 bit-exact, 작업량/digest 및 16-query 논리 이벤트 순서 비교. 본 측정도 같은 W별 query 작업량·Top-K를 재검산했다.
- 선택 모드 late-prepare도 W1/W4 실제32-query 동등성을 확인했다. 이 모드의10k 성능 실험은 수행하지 않았다.
- 그래프 backing/PFN은 세션 내 유지하고 검색 객체·helper는 각 cell에서 새로 만든다. 각 cell 시작에만 cache/EPT를 cold로 만들며 쿼리 중간에는 초기화하지 않는다.
- 백엔드는 CMM-H 후 SSD 순서다. 각 백엔드 내부에서 모드 순서를 교대했다. 두 장치의 캐시 구조·물리 LPN 배치는 동일하지 않다.
- W4에서도 CMM-H helper는1개이며 한 batch의 새 페이지를 순차적으로 읽는다. SSD-Async는 여러 I/O를 동시에 발행하므로 W4의 읽기 병렬성이 같다고 해석하지 않는다.

## E0: 바이트 접근 검증

| 조건 | 첫 NAND / 다른 line 추가 NAND | 준비 시간 µs (3회 평균) | probe µs (3회 평균) |
|---|---:|---:|---:|
| main | 1 / 0 | 146.139 | 0.903 |
| helper | 1 / 0 | 132.556 | 0.769 |
| dram | 0 / 0 | 11.015 | 0.678 |

PFN/NUMA, 별도 CPU, 첫 접근의40µs NAND 모델 이벤트를 함께 확인했다. 준비 시간에는 호출/헬퍼 전달 비용도 포함된다. 페이지 전체가 CPU cache에 들어갔다는 증거는 아니다.

## 페이지 보관 공간

실행 metadata의 T1 할당량이다. 추가 SSD host FIFO는0이며, 아래 scratch 및 이전 페이지 보관 공간은 유지한다. PQ/후보 scratch/그래프 backing을 합친 전체 RSS를 뜻하지 않는다.

| Backend | W | sector_scratch B | last_pages B | Partition mapping B |
|---|---:|---:|---:|---:|
| cmmh | 1 | 0 | 0 | 3060000008 |
| cmmh | 4 | 0 | 0 | 3060000008 |
| ssd | 1 | 524288 | 8192 | 3060000008 |
| ssd | 4 | 524288 | 32768 | 3060000008 |

## W=1 전체 성능

평균 ± 반복 간 sample SD. CPU는 guest thread CPU clock 측정값이다. P50/P95와 전체 작업량은 [CSV](artifacts/iv-a-20261129-a1/aggregated.csv)에 있다.

| Mode | Recall@10 % | Mean ms | P99 ms | Logical pages/query | NAND reads/query | Main CPU ms | Helper CPU ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| SSD-Async | 98.572 | 14.839 ± 0.048 | 18.004 ± 0.010 | 235.915 | 235.915 ± 0.000 | 9.089 ± 0.035 | 0.000 ± 0.000 |
| SSD-Sync | 98.572 | 19.541 ± 0.018 | 24.323 ± 0.047 | 235.915 | 235.915 ± 0.000 | 9.000 ± 0.011 | 0.000 ± 0.000 |
| CMM-H-Load | 98.572 | 21.020 ± 2.700 | 36.055 ± 13.765 | 235.915 | 221.822 ± 0.000 | 21.016 ± 2.699 | 0.000 ± 0.000 |
| CMM-H-Prefetch | 98.572 | 16.796 ± 0.005 | 20.426 ± 0.017 | 235.915 | 221.822 ± 0.000 | 8.639 ± 0.012 | 12.511 ± 0.007 |
| CMM-H-HelperWait | 98.572 | 23.375 ± 2.280 | 38.095 ± 18.511 | 235.915 | 221.822 ± 0.000 | 8.707 ± 0.388 | 13.603 ± 1.962 |
| CMM-H-LateLoad | 98.572 | 23.381 ± 7.588 | 39.593 ± 27.237 | 235.915 | 221.822 ± 0.000 | 23.374 ± 7.582 | 0.000 ± 0.000 |

## W=4 전체 성능

평균 ± 반복 간 sample SD. CPU는 guest thread CPU clock 측정값이다. P50/P95와 전체 작업량은 [CSV](artifacts/iv-a-20261129-a1/aggregated.csv)에 있다.

| Mode | Recall@10 % | Mean ms | P99 ms | Logical pages/query | NAND reads/query | Main CPU ms | Helper CPU ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| SSD-Async | 98.593 | 7.977 ± 0.022 | 10.055 ± 0.036 | 250.854 | 250.854 ± 0.000 | 7.903 ± 0.020 | 0.000 ± 0.000 |
| CMM-H-Load | 98.593 | 19.555 ± 0.011 | 24.329 ± 0.068 | 250.854 | 227.744 ± 0.000 | 19.552 ± 0.011 | 0.000 ± 0.000 |
| CMM-H-Prefetch | 98.593 | 14.918 ± 0.093 | 18.347 ± 0.531 | 250.854 | 227.744 ± 0.000 | 8.158 ± 0.009 | 12.015 ± 0.109 |

동일한 W에서 모든 모드의 query별 작업량은 일치한다. 아래는 본 측정의 query당 평균이다.

| W | Exact distances | PQ distances | Target | Remaining | Extra expand |
|---:|---:|---:|---:|---:|---:|
| 1 | 3774.632 | 84895.217 | 235.915 | 3538.718 | 3538.718 |
| 4 | 4013.670 | 90487.396 | 250.854 | 3762.816 | 3762.816 |

## 비교와 해석

양수 latency reduction은 개선, 양수 NAND/CPU change는 비용 증가다.

| W | Baseline → Test | Latency reduction % | NAND change % | Guest CPU change % |
|---:|---|---:|---:|---:|
| 1 | SSD-Sync → SSD-Async | 24.06 | 0.000 | 0.99 |
| 1 | CMM-H-Load → CMM-H-Prefetch | 20.10 | 0.000 | 0.64 |
| 1 | CMM-H-HelperWait → CMM-H-Prefetch | 28.15 | 0.000 | -5.19 |
| 1 | CMM-H-LateLoad → CMM-H-Prefetch | 28.16 | 0.000 | -9.51 |
| 1 | CMM-H-Load → CMM-H-HelperWait | -11.20 | 0.000 | 6.16 |
| 4 | CMM-H-Load → CMM-H-Prefetch | 23.71 | -0.000 | 3.18 |

W1/W4 개선율 차이가10%p 이내이고 부호가 같아 W4 HelperWait/SSD-Sync 추가10k 대조군은 생략했다. 이 두 모드의 W4 실제32-query E1 검증은 수행했다.

W=1에서 Load 대비 Prefetch의 검색 지연 개선율은 20.10% (양수: 감소)이며, NAND 읽기 변화는 +0.000%다. 같은 query의 작업량과 결과가 같으므로 탐색량 변화로 설명할 수는 없다. 접근 시점·캐시 축출·재접근과 helper 실행 비용은 함께 고려해야 한다.

W=4에서 Load 대비 Prefetch의 검색 지연 개선율은 23.71% (양수: 감소)이며, NAND 읽기 변화는 -0.000%다. 같은 query의 작업량과 결과가 같으므로 탐색량 변화로 설명할 수는 없다. 접근 시점·캐시 축출·재접근과 helper 실행 비용은 함께 고려해야 한다.

## 반복 변동과 추가 확인

원래 3회의 값은 느린 실행도 모두 포함했다. 원래 조건별 평균 지연의 sample CV가5%를 넘으면 같은 설정으로10k 반복을2회 추가한다는 기준을 적용했다. 추가 반복은 별도 backing 세션이므로 원래3회 통계와 합치지 않았다. 모드 순서는 교대했으나 시간에 따른 호스트/에뮬레이터 변동을 완전히 제거하지 못한다.

| W | Mode | 원래 r1/r2/r3 ms | Sample CV % | 추가 r4/r5 ms |
|---:|---|---|---:|---|
| 1 | CMM-H-HelperWait | 22.058 / 22.061 / 26.007 | 9.75 | 22.163 / 22.136 |
| 1 | CMM-H-Prefetch | 16.802 / 16.794 / 16.792 | 0.03 | 기준 미해당 |
| 1 | CMM-H-LateLoad | 19.002 / 18.997 / 32.142 | 32.45 | 19.043 / 19.040 |
| 1 | CMM-H-Load | 19.618 / 19.310 / 24.133 | 12.85 | 19.425 / 19.369 |
| 4 | CMM-H-Prefetch | 14.905 / 15.017 / 14.833 | 0.62 | 기준 미해당 |
| 4 | CMM-H-Load | 19.564 / 19.558 / 19.543 | 0.06 | 기준 미해당 |
| 1 | SSD-Async | 14.800 / 14.823 / 14.892 | 0.32 | 기준 미해당 |
| 1 | SSD-Sync | 19.558 / 19.521 / 19.544 | 0.09 | 기준 미해당 |
| 4 | SSD-Async | 7.978 / 7.998 / 7.953 | 0.28 | 기준 미해당 |

추가 확인 6회도 query별 결과/작업량 동등성과 실제 NAND counter를 검산했다. 상세값은 [variability_repeats.csv](artifacts/iv-a-20261129-a1/variability_repeats.csv)에 있다.

추가 반복의 NAND 읽기는 221.8411회/query다. 최초 W1 세션의221.8224회/query와 작은 차이가 있으며, 별도 세션의 backing/PFN 배치를 동일하다고 가정하지 않는다. 추가 반복에서는 느려진 r3 수준의 지연 증가가 재현되지 않았다.

W1 HelperWait r3는 앞선 약22.06ms에서26.01ms로, LateLoad r3도 약19.00ms에서32.14ms로 증가했다. 검색 결과·작업량·NAND 수는 같았다. HelperWait 구간의 host runqueue 지연은 이 증가를 설명할 만큼 크지 않았고, 사후 확인한 thermal throttling counter는0이었다. 변화 전후의 CPU 주파수 기준 자료가 없어 원인을 특정하지 않는다. 이 변동은 평균 기반 개선율의 불확실성이며, 큰 차이를 곧바로 파이프라인의 인과 효과로 해석하지 않는다.

## 실행 구간과 중첩

[지연 breakdown PDF](artifacts/iv-a-20261129-a1/figures/latency_breakdown.pdf) · [실행 순서 개념도 PDF](artifacts/iv-a-20261129-a1/figures/execution_order.pdf) · [NAND/CPU PDF](artifacts/iv-a-20261129-a1/figures/nand_and_guest_cpu.pdf) · [Guest overlap PDF](artifacts/iv-a-20261129-a1/figures/guest_overlap.pdf).

각 query에서 prepare/submit + remaining + cached + wait + target + other = total로 검산했다. Remaining/target 경과 시간에는 직접 접근 대기도 포함된다. 중첩된 load나 helper CPU를 wall-time stack에 더하지 않았다.

W1 경과 시간 breakdown (µs/query, 반복 평균):

| Mode | Prepare/submit | Remaining | Wait | Target | Cached | Other |
|---|---:|---:|---:|---:|---:|---:|
| SSD-Async | 1581.005 | 5044.228 | 6228.430 | 510.706 | 13.156 | 1461.001 |
| SSD-Sync | 1515.884 | 5055.310 | 11006.199 | 487.297 | 13.183 | 1463.002 |
| CMM-H-Load | 12263.072 | 6424.039 | 23.573 | 559.287 | 15.892 | 1734.588 |
| CMM-H-Prefetch | 413.473 | 5625.408 | 8719.745 | 541.448 | 13.214 | 1482.530 |
| CMM-H-HelperWait | 416.663 | 5611.151 | 15293.761 | 556.164 | 13.273 | 1484.309 |
| CMM-H-LateLoad | 107.702 | 7769.181 | 25.523 | 13253.444 | 20.304 | 2204.404 |

| Mode | 창 시작 query | Overlap µs/traced query | Load–remaining overlap % |
|---|---:|---:|---:|
| CMM-H-HelperWait | 0 | 0.000 | 0.00 |
| CMM-H-Prefetch | 0 | 8144.094 | 64.69 |
| CMM-H-Load | 0 | 0.000 | 0.00 |
| CMM-H-HelperWait | 4992 | 0.000 | 0.00 |
| CMM-H-Prefetch | 4992 | 5364.090 | 48.03 |
| CMM-H-Load | 4992 | 0.000 | 0.00 |
| CMM-H-HelperWait | 9984 | 0.000 | 0.00 |
| CMM-H-Prefetch | 9984 | 6000.098 | 51.42 |
| CMM-H-Load | 9984 | 0.000 | 0.00 |

각 trace는 cold에서 시작한 전체10k 순서를 그대로 실행하고 해당16개만 기록했다. 비율은 load 구간 합집합과 remaining의 교집합을 전체 샘플에 합산하여 계산했다. 성능 표에는 이 trace 실행 지연을 사용하지 않았다.

## 측정 범위와 한계

- CMM-H NAND 계측은 고정 Cylon V2 빌드의 read-and-reset window API다. 시작0/종료 interval counter를 검증했으며 검색 도중 reset은 없다. 노출되지 않는 hardware generation을 합성하지 않았다.
- NAND 수는 모델이 발행한 읽기다. 논리 page touch/I/O 수로 대체하지 않았다. Main/helper 기원별 attribution 및 재읽기 분해는 null이며, demand 분류만으로 추론하지 않는다.
- Guest overlap은 load 호출–remaining 경과 시간의 중첩이다. host NAND와 guest clock을 보정하지 않았으므로 NAND 서비스–순수 CPU 연산 중첩은 N/A다. SSD submit–wait 구간도 실제 SSD 서비스 시간으로 해석하지 않는다.
- E1의 독립 host device trace는 NAND 이벤트 수와40µs service를 검증한다. E4는 guest sampled trace와 전체 stream NAND window만 수집했다.
- 고정 Cylon host trace ring은 최대10M 이벤트다. E1에서 NAND 읽기당 약14개 이벤트가 기록되어, 10k 전체 stream은 이 한도를 넘을 것으로 예상된다. 따라서 전체 host trace를 수집했다고 주장하지 않으며, E4의 host NAND–guest 연산 정밀 결합은 미수행이다.
- Trace 이벤트 기록 자체가 실행 구간과 중첩 비율에 영향을 줄 수 있다. Overlap 수치는 계측된16-query 창의 값이며 trace-OFF 본 측정에서 은닉된 시간을 직접 추정하는 값이 아니다.
- Guest main/helper CPU와 host vCPU/FTL/poller 비용은 별도 [host_cpu.csv](artifacts/iv-a-20261129-a1/host_cpu.csv)로 보고한다. 두 domain을 더하지 않는다. Host 값은 외부 gate 경계와 tick 해상도의 영향을 받는다.
- Guest CPU는 VM 내부 thread CPU clock의 계상값이다. EPT fault 중 guest thread가 scheduler에서 잠드는 AIO와 같은 방식으로 처리된다고 가정하지 않는다. 이 값을 순수 거리 계산 시간이나 실제 CMM-H에서 필요한 물리 CPU 비용으로 환산하지 않는다.
- Host thread 역할은 이름 대신 검증된 TID/affinity 매핑으로 구분했다. Poller가 vCPU 이름을 상속할 수 있다. Host 비용에는 idle polling도 포함되며 idle baseline을 뺀 값이 아니다.
- 동일10k 쿼리의3회 반복을 독립30k 표본으로 취급하지 않는다. 3회만으로 광범위한 통계적 일반화를 하지 않는다.
- 실제 CMM-H prefetch API를 시험한 결과가 아니다. 별도 helper demand load로 선행 읽기 실행 방식을 모사한 Cylon 모델 결과다. SSD보다 보편적으로 빠르다는 주장이나 PCIe 인터페이스만의 인과 주장은 하지 않는다.
- Channel transfer latency는0으로 설정되어 있으며 실제 PCIe/CXL 전송량·대역폭을 측정하지 않았다. SSD와 CMM-H의 절대 지연 차이를 물리 링크 특성 하나에 귀속하지 않는다.
- 준비/계측 연결 오류와 controller 전환 기록은 보존했다. 실패한 partial run은 본 통계에 포함하지 않았다. 호스트 재부팅·kernel/firmware 변경·자동 sudo 갱신은 수행하지 않았다.

## 재현 및 원자료

구현은 저장소 README와 [장치 실행 규약](docs/DEVICE_RUNS.md)을 따른다. 실제 실행 명령·계획·CPU/PFN/장치 로그와 counter 원자료는 아래 경로에 보존했다. VM/입력 파일은 저장소에 포함하지 않는다.

- 원자료: `/home/ohdh95/graduate_work/results/raw/IV-A-PageSearch/iv-a-20261129-a1`.
- 후처리: `/home/ohdh95/graduate_work/results/processed/IV-A-PageSearch/iv-a-20261129-a1`.
- 표: [runs.csv](artifacts/iv-a-20261129-a1/runs.csv), [aggregated.csv](artifacts/iv-a-20261129-a1/aggregated.csv), [equivalence.csv](artifacts/iv-a-20261129-a1/equivalence.csv), [overlap.csv](artifacts/iv-a-20261129-a1/overlap.csv).
- Source/input/build provenance와 gate controller snapshot은 [artifacts](artifacts/iv-a-20261129-a1)에 보존한다.
- 후처리 명령: `python3 -B /home/ohdh95/graduate_work/scripts/iv_a_report.py`. 단일 backend 수집은 인증·준비된 VM에서 `python3 -B scripts/iv_a_collect.py cmmh --session` 또는 `ssd --session`이다.

논문 IV-A에서는 실제 API를 모사한 helper라는 범위, 동일 작업량 검증, 준비/대기 은닉과 NAND 비용의 차이를 함께 설명한다. 위 표와 개념도·breakdown을 우선 사용하고, 기존 초록/결론에서 PCIe 전송 일반론으로 이 결과를 확대하지 않는다.
