# IV-A 최소 가설 검증 결과

**새 본 성능6/6회 수집·검산 완료.** Run `iv-a-pilot-20261130-a1`. 각10,000쿼리1회, 상세trace OFF. 이전 결과를 합치지 않았다. [조건·재현](README.md).

| Backend | Mode | Mean ms | NAND/query | Recall@10 % | Prepare/submit ms | Wait ms | Remaining ms | Main CPU ms | Helper CPU ms |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| ssd | ssd-sync | 11.172610 | 250.854400 | 98.593002 | 0.694663 | 3.240205 | 5.224207 | 8.087198 | 0.000000 |
| ssd | ssd-async | 8.033156 | 250.854400 | 98.593002 | 0.661301 | 0.136052 | 5.222506 | 7.958998 | 0.000000 |
| cmmh | late-prepare | 19.579780 | 227.742700 | 98.593002 | 0.024353 | 11.866084 | 5.637755 | 19.579860 | 0.000000 |
| cmmh | sync-load | 19.599062 | 227.742700 | 98.593002 | 11.886932 | 0.006578 | 5.677150 | 19.599203 | 0.000000 |
| cmmh | parallel-load | 12.289063 | 227.742700 | 98.593002 | 0.250607 | 4.266671 | 5.682616 | 8.339411 | 13.820787 |
| cmmh | parallel-prefetch | 8.359944 | 227.742700 | 98.593002 | 0.306160 | 0.103034 | 5.872400 | 8.299030 | 13.611427 |

| 비교 | Test / baseline | 지연 감소율 % | NAND 변화율 % | Prepare+wait 변화 ms | Remaining 변화 ms |
|---|---:|---:|---:|---:|---:|
| ssd-sync → ssd-async | 0.719004 | 28.099552 | 0.000000 | -3.137515 | -0.001700 |
| late-prepare → sync-load | 1.000985 | -0.098479 | 0.000000 | 0.003073 | 0.039395 |
| parallel-load → parallel-prefetch | 0.680275 | 31.972488 | 0.000000 | -4.108084 | 0.189784 |

감소율은 `(baseline−test)/baseline×100`이며 음수는 지연 증가다. NAND 변화율은 `(test−baseline)/baseline×100`이다. 반복SD/통계적 유의성은 산출하지 않았다.

## 가설의 예비 판단

- **H1: 예상 방향을 지지하는 관측.** ssd-sync→ssd-async 지연 감소율 28.100%, NAND 변화 0.000%, 준비+대기 변화 -3.137515ms.
- **H2: 예상 방향을 지지하는 관측.** late-prepare→sync-load 지연 감소율 -0.098%, NAND 변화 0.000%, 준비+대기 변화 0.003073ms.
- **H3: 예상 방향을 지지하는 관측.** parallel-load→parallel-prefetch 지연 감소율 31.972%, NAND 변화 0.000%, 준비+대기 변화 -4.108084ms.

H1의 준비·대기 비용은 3.934867→0.797353ms로 3.137515ms 줄었고, 전체 지연 감소 3.139453ms와 거의 같았다. Remaining은 5.224207→5.222506ms로 유사했다.

H2의 전체 지연 차이는 +0.019282ms였다. 준비·대기 비용은 11.890437→11.893510ms였으며, 순차 demand load 위치를 앞당겨도 이번 실행에서는 개선이 관측되지 않았다. 약0.10% 차이를 반복 변동성과 분리해 판단할 수는 없다.

H3의 준비·대기 비용은 4.517278→0.409194ms로 4.108084ms 줄었다. Remaining은 5.682616→5.872400ms로 0.189784ms 증가했으나, 전체 지연은 3.929119ms 감소했다. Main CPU는 8.339411→8.299030ms, helper CPU 합은 13.820787→13.611427ms였다. 이는 동일한 H4에서 노출된 대기 비용이 감소한 관측이며, 실제 NAND–연산 교집합을 측정한 결과는 아니다.

H3의 감소율은 H1보다 3.87%p 컸다. 장치별 캐시 구조와 데이터 보관 방식이 달라 이를 CMM-H의 절대적인 장치 우위나 인터페이스만의 효과로 해석하지 않는다.

H2는 H1보다 지연 개선율이 작은지를 기준으로 판단했다. LatePrepare와 SyncLoad 모두 명시적인 읽기–연산 중첩 OFF다. H3는 H4와 병렬 읽기방식을 유지하고 wait위치만 바꾼 비교다. 세 가설 모두 이번 단일 실행에서 예상 방향과 부합했지만, 반복 실험에서 재현되는지는 아직 검증하지 않았다.

참고로 SyncLoad→ParallelPrefetch 지연 감소율은 57.345%다. 이 차이에는 읽기 병렬화·helper CPU 자원·대기위치 효과가 함께 포함되어 overlap 단독 효과가 아니다.

## 검증과 한계

여섯 조건 모두 query별 Top-K ID/거리 bits, logical page requests, exact/PQ·target/remaining/extra 작업량과 algorithm digest, Recall이 일치했다. Backend간 input provenance도 동일하다. CPU/NUMA/device 설정·cold/zero·정상40µs·CMM-H retained backing/PFN샘플 검사도 통과했다. 원자료 및 검증 기록은 각 session에 보존했다.
이번 실행에는 guest/native trace가 없으므로 새로운 NAND 동시성 또는 load–remaining 중첩률을 보고하지 않는다. 대기 위치와 phase breakdown에 근거한 n=1 예비 판단이며, 반복 변동성·통계적 유의성·실제 중첩시간·SSD대CMM-H 절대우위·인터페이스만의 인과효과를 입증하지 않는다. 모델발행 NAND수는 논리page수나 CXL miss rate가 아니다. 일반 demand load의 명시적인 비동기 발행/완료 분리 문제와 Cylon+ EPT fault 제약을 구분한다. Helper는 실제 SW Prefetch API의 구현이 아닌 실행방식 모사다.
LatePrepare의 wait열에는 늦은 페이지 준비가 포함된다. Remaining wall time은 메모리 stall을 포함하고, helper CPU는 wall-time stack에 더하지 않았다. 전체PFN walk가 아니라 backing의 샘플검증이다.

[구성별 CSV](processed/pilot-summary.csv) · [비교 CSV](processed/pilot-comparisons.csv) · [동일성 검증](processed/equivalence.json) · [가설 판정](processed/hypotheses.json) · [provenance](processed/provenance.json)

[정규화 지연 PDF](processed/figures/pilot-normalized-latency.pdf) · [지연 breakdown PDF](processed/figures/pilot-latency-breakdown.pdf).

이번 성능 수집은 중단이나 재실행 없이 완료됐다. collection-status와 원본 controller/bootstrap 로그, 두 VM의 clean-close 기록을 보존했다. Slack 전달 증거는 로컬 raw cohort에 보존한다.
